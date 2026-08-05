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


def test_ignoriert_suchformular_folgt_bewerbungslink():
    """Suchformular auf Aggregatorseite sollte ignoriert werden."""
    client = client_mit(
        {
            "https://www.get-in-it.de/jobs": (
                '<form><input type="search" required></form>'
                '<a href="https://boards.greenhouse.io/x/jobs/1">Jetzt bewerben</a>'
            ),
            "https://boards.greenhouse.io/x/jobs/1": FORMULAR,
        }
    )
    assert finde_formular("https://www.get-in-it.de/jobs", client) == (
        "https://boards.greenhouse.io/x/jobs/1"
    )


def test_ignoriert_newsletter_formular_folgt_bewerbungslink():
    """Newsletter-Feld auf Aggregatorseite sollte ignoriert werden."""
    client = client_mit(
        {
            "https://www.arbeitsagentur.de/job/42": (
                '<form><input type="email" required placeholder="Newsletter"></form>'
                '<a href="https://personio.example.com/job">Jetzt bewerben</a>'
            ),
            "https://personio.example.com/job": FORMULAR,
        }
    )
    assert finde_formular("https://www.arbeitsagentur.de/job/42", client) == (
        "https://personio.example.com/job"
    )


def test_ignoriert_login_formular_folgt_bewerbungslink():
    """Login-Formular sollte ignoriert werden."""
    client = client_mit(
        {
            "https://www.example.org/j": (
                '<form><input type="password" required></form>'
                '<a href="https://x.jobs.personio.de/job/9">Jetzt bewerben</a>'
            ),
            "https://x.jobs.personio.de/job/9": FORMULAR,
        }
    )
    assert finde_formular("https://www.example.org/j", client) == (
        "https://x.jobs.personio.de/job/9"
    )


def test_ignoriert_cookie_banner_folgt_bewerbungslink():
    """Cookie-Consent-Banner sollte ignoriert werden."""
    client = client_mit(
        {
            "https://www.get-in-it.de/job/99": (
                '<form><input type="checkbox" required value="1"></form>'
                '<a href="https://boards.greenhouse.io/x/jobs/2">Jetzt bewerben</a>'
            ),
            "https://boards.greenhouse.io/x/jobs/2": FORMULAR,
        }
    )
    assert finde_formular("https://www.get-in-it.de/job/99", client) == (
        "https://boards.greenhouse.io/x/jobs/2"
    )


def test_erkennt_echtes_formular_mit_consent_haekchen():
    """Echtes Bewerbungsformular mit Consent-Häkchen am Ende sollte erkannt werden."""
    echtes_formular = (
        '<form>'
        '<input type="text" name="first_name" required>'
        '<textarea name="cover_letter" required></textarea>'
        '<input type="file" name="resume" required>'
        '<input type="checkbox" name="consent" required> Datenschutz akzeptiert'
        '</form>'
    )
    client = client_mit(
        {"https://boards.greenhouse.io/x/jobs/3": echtes_formular}
    )
    assert finde_formular("https://boards.greenhouse.io/x/jobs/3", client) == (
        "https://boards.greenhouse.io/x/jobs/3"
    )


def test_erkennt_formular_mit_email_und_attachment():
    """Echtes Formular mit type=email und Dateiupload sollte erkannt werden."""
    formular = (
        '<form>'
        '<input type="email" name="email" required>'
        '<input type="file" name="attachment" required>'
        '</form>'
    )
    client = client_mit({"https://example.com/form": formular})
    assert finde_formular("https://example.com/form", client) == "https://example.com/form"


def test_erkennt_formular_mit_tel_email_file():
    """Echtes Formular mit Standard-HTML5-Feldern sollte erkannt werden."""
    formular = (
        '<form>'
        '<input type="tel" name="telefon" required>'
        '<input type="email" name="kontakt" required>'
        '<input type="file" name="dokument" required>'
        '</form>'
    )
    client = client_mit({"https://example.com/form": formular})
    assert finde_formular("https://example.com/form", client) == "https://example.com/form"


def test_lehnt_support_ticket_ab():
    """Support-Ticket mit Anhang sollte NICHT als Bewerbungsformular gelten."""
    support_ticket = (
        '<form>'
        '<input type="text" name="ticket_id">'
        '<input type="email" name="customer_email">'
        '<input type="file" name="attachment">'
        '</form>'
    )
    client = client_mit(
        {
            "https://support.example.com/ticket": support_ticket,
            "https://jobs.example.com/form": FORMULAR,
        }
    )
    # Mit Bewerbungslink sollte dem Link folgen, nicht das Support-Formular akzeptieren
    seite_mit_link = (
        support_ticket + '<a href="https://jobs.example.com/form">Jetzt bewerben</a>'
    )
    client = client_mit(
        {
            "https://support.example.com/ticket": seite_mit_link,
            "https://jobs.example.com/form": FORMULAR,
        }
    )
    assert finde_formular("https://support.example.com/ticket", client) == (
        "https://jobs.example.com/form"
    )


def test_lehnt_kontaktformular_ab():
    """Kontaktformular mit Datei-Upload sollte NICHT als Bewerbungsformular gelten."""
    kontakt = (
        '<form>'
        '<input type="text" name="contact_name">'
        '<input type="email" name="contact_email">'
        '<input type="text" name="subject">'
        '<input type="file" name="document">'
        '</form>'
    )
    # Allein sollte es nicht erkannt werden
    client = client_mit({"https://contact.example.com/": kontakt})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://contact.example.com/", client)


def test_lehnt_datenfreigabe_formular_ab():
    """Dokumenten-Freigabe-Formular sollte NICHT als Bewerbungsformular gelten."""
    dateifreigabe = (
        '<form>'
        '<input type="email" name="recipient_email">'
        '<input type="file" name="datei">'
        '</form>'
    )
    client = client_mit({"https://share.example.com/": dateifreigabe})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://share.example.com/", client)


def test_lehnt_datei_plus_submit_ab():
    """Nur Datei + Submit-Button sollte NICHT als Bewerbungsformular gelten."""
    minimal = (
        '<form>'
        '<input type="file" name="datei">'
        '<input type="submit" value="Hochladen">'
        '</form>'
    )
    client = client_mit({"https://upload.example.com/": minimal})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://upload.example.com/", client)
