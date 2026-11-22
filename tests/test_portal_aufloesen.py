from pathlib import Path

import httpx
import pytest

from bewerbung.portal.aufloesen import (
    FormularNichtGefunden,
    _kandidaten,
    bekanntes_system,
    finde_formular,
)

FIXTURES = Path(__file__).parent / "fixtures" / "formulare"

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
                '<form><input type="search" name="q" id="q" required></form>'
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
                '<form><input type="email" name="newsletter_email" id="nl" required '
                'placeholder="Newsletter"></form>'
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
                '<form>'
                '<input type="text" name="benutzer" id="benutzer" required>'
                '<input type="password" name="passwort" id="passwort" required>'
                '</form>'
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
                '<form>'
                '<input type="checkbox" name="cookie_consent" id="cc" required value="1">'
                '</form>'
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


# -- Echte Formulare, die erkannt werden muessen ---------------------------


def test_erkennt_greenhouse_formular():
    """Der haeufigste Fall: Greenhouse mit Name, E-Mail und Lebenslauf."""
    greenhouse = (
        '<form>'
        '<input type="text" name="first_name" id="first_name" required>'
        '<input type="text" name="last_name" id="last_name" required>'
        '<input type="email" name="email" id="email" required>'
        '<input type="file" name="resume" id="resume">'
        '</form>'
    )
    client = client_mit({"https://boards.greenhouse.io/x/jobs/10": greenhouse})
    assert finde_formular("https://boards.greenhouse.io/x/jobs/10", client) == (
        "https://boards.greenhouse.io/x/jobs/10"
    )


def test_erkennt_personio_formular():
    """Personio benennt deutsch - das darf kein Unterschied sein."""
    personio = (
        '<form>'
        '<input type="text" name="vorname" id="vorname" required>'
        '<input type="text" name="nachname" id="nachname" required>'
        '<input type="file" name="lebenslauf" id="lebenslauf" required>'
        '</form>'
    )
    client = client_mit({"https://x.jobs.personio.de/job/11": personio})
    assert finde_formular("https://x.jobs.personio.de/job/11", client) == (
        "https://x.jobs.personio.de/job/11"
    )


def test_erkennt_formular_ohne_datei_upload():
    """Ohne Upload, aber mit bewerbungstypischem Feldnamen - reicht."""
    ohne_upload = (
        '<form>'
        '<input type="text" name="first_name" id="first_name" required>'
        '<input type="email" name="email" id="email" required>'
        '</form>'
    )
    client = client_mit({"https://jobs.example.com/12": ohne_upload})
    assert finde_formular("https://jobs.example.com/12", client) == (
        "https://jobs.example.com/12"
    )


def test_erkennt_typlose_felder_vor_spaeterem_datei_feld():
    """<input> ohne type ist ein Textfeld. Die Reihenfolge im HTML darf die
    Entscheidung nicht aendern."""
    typlos = (
        '<form>'
        '<input name="anrede" id="anrede">'
        '<input name="wohnort" id="wohnort">'
        '<input type="file" name="anhang" id="anhang">'
        '</form>'
    )
    client = client_mit({"https://jobs.example.com/13": typlos})
    assert finde_formular("https://jobs.example.com/13", client) == (
        "https://jobs.example.com/13"
    )


def test_erkennt_eigenbau_formular_mit_nachricht_und_datei():
    """Ein Nachrichtenfeld ist in Bewerbungsformularen voellig normal. Wer
    "nachricht" pauschal ausschliesst, wirft echte Formulare weg."""
    eigenbau = (
        '<form>'
        '<input type="text" name="name" id="name" required>'
        '<input type="email" name="email" id="email" required>'
        '<input type="tel" name="telefon" id="telefon">'
        '<textarea name="nachricht" id="nachricht"></textarea>'
        '<input type="file" name="datei" id="datei" required>'
        '</form>'
    )
    client = client_mit({"https://firma.example.com/karriere/bewerben": eigenbau})
    assert finde_formular("https://firma.example.com/karriere/bewerben", client) == (
        "https://firma.example.com/karriere/bewerben"
    )


def test_erkennt_echte_greenhouse_vorlage():
    """Echtes Greenhouse-Markup benennt die Felder "job_application[first_name]".
    Die Namensliste greift dort nicht - die Strukturregel muss es auffangen."""
    roh = (FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8")
    client = client_mit({"https://boards.greenhouse.io/x/jobs/14": roh})
    assert finde_formular("https://boards.greenhouse.io/x/jobs/14", client) == (
        "https://boards.greenhouse.io/x/jobs/14"
    )


# -- Die Form-Grenze -------------------------------------------------------


def test_lehnt_dieselben_felder_ohne_form_huelle_ab():
    """Gegenprobe zum Test darueber: dasselbe Markup ohne <form> ist kein
    Formular mehr."""
    roh = (FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8")
    ohne_huelle = roh.replace("<form>", "").replace("</form>", "")
    client = client_mit({"https://www.jobexport.de/stelle/14": ohne_huelle})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://www.jobexport.de/stelle/14", client)


def test_streunendes_form_ende_verdeckt_das_echte_formular_nicht():
    """Ein <\\form> ohne Anfang darf den Zaehler nicht negativ machen - sonst
    verschwindet das echte Formular dahinter."""
    seite = '</form><form><input id="v" name="vorname" required></form>'
    client = client_mit({"https://firma.example.com/bewerben": seite})
    assert finde_formular("https://firma.example.com/bewerben", client) == (
        "https://firma.example.com/bewerben"
    )


def test_lehnt_formularloses_resume_widget_ab():
    """Ein loses <input name="resume"> ohne <form> herum ist ein Such-Widget,
    kein Bewerbungsformular. Ohne Form-Grenze wuerde die Aggregatorseite selbst
    zurueckgegeben - und die Bewerbung landete am falschen Ort."""
    aggregator = (
        '<div class="lebenslauf-suche">'
        '<label for="resume">Nach Lebenslaeufen suchen</label>'
        '<input id="resume" name="resume">'
        '<input id="ort" name="ort" type="text">'
        '<input id="datei" name="datei" type="file">'
        '</div>'
        '<a href="https://boards.greenhouse.io/x/jobs/7">Jetzt bewerben</a>'
    )
    client = client_mit(
        {
            "https://www.jobexport.de/stelle/7": aggregator,
            "https://boards.greenhouse.io/x/jobs/7": FORMULAR,
        }
    )
    assert finde_formular("https://www.jobexport.de/stelle/7", client) == (
        "https://boards.greenhouse.io/x/jobs/7"
    )


# -- Grundeigenschaften der Suche -----------------------------------------


def test_verwirft_nicht_http_schemata():
    """javascript:, mailto: und data: sind keine Seiten, denen man folgt."""
    seite = (
        '<a href="javascript:bewerben()">Jetzt bewerben</a>'
        '<a href="mailto:jobs@example.org">Jetzt bewerben</a>'
        '<a href="data:text/plain,hallo">Jetzt bewerben</a>'
    )
    client = client_mit({"https://www.yourfirm.de/job/1": seite})
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://www.yourfirm.de/job/1", client)


def test_kette_laeuft_in_die_begrenzung():
    """Liegt das Formular weiter weg als erlaubt, wird nicht geraten."""
    seiten = {
        "https://a.example.org/": '<a href="https://b.example.org/">Jetzt bewerben</a>',
        "https://b.example.org/": '<a href="https://c.example.org/">Jetzt bewerben</a>',
        "https://c.example.org/": '<a href="https://d.example.org/">Jetzt bewerben</a>',
        "https://d.example.org/": FORMULAR,
    }
    with pytest.raises(FormularNichtGefunden):
        finde_formular("https://a.example.org/", client_mit(seiten), max_spruenge=3)


def test_einzelner_fehlerstatus_unterbricht_die_suche_nicht():
    """Ein toter Link nimmt dem naechsten nicht die Chance."""
    seiten = {
        "https://www.yourfirm.de/job/5": (
            '<a href="https://tot.example.org/">Jetzt bewerben</a>'
            '<a href="https://boards.greenhouse.io/x/jobs/5">Jetzt bewerben</a>'
        ),
        "https://boards.greenhouse.io/x/jobs/5": FORMULAR,
    }
    assert finde_formular("https://www.yourfirm.de/job/5", client_mit(seiten)) == (
        "https://boards.greenhouse.io/x/jobs/5"
    )


@pytest.mark.parametrize(("url", "erwartet"), [
    ("https://jobs.ashbyhq.com/beispiel/1/application", True),
    ("https://firma.softgarden.io/job/1", True),
    ("https://JOBS.LEVER.CO/x", True),
    ("https://andere.example/?weiter=jobs.lever.co", False),
    ("https://jobs.lever.co.andere.example/", False),
    ("https://jobs.example/apply", False),
])
def test_bekanntes_system(url, erwartet):
    assert bekanntes_system(url) is erwartet


def test_kandidat_ueber_den_titel_des_links():
    html = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'
    assert _kandidaten(html, "https://jobs.beispiel.de/stelle/42") == [
        "https://jobs.beispiel.de/stelle/42/apply"
    ]


def test_kandidat_apply_als_text_und_als_pfad():
    html = (
        '<a href="/stelle/7/apply">Mehr</a>'
        '<a href="/x">Apply</a>'
        '<a href="/y"> bewerben </a>'
        '<a href="/z" title="Jetzt bewerben">Los</a>'
        '<a href="/t">Jetzt bewerben</a>'
        '<a href="/stelle/8/apply/">Details</a>'
        '<a href="/nichts">Impressum</a>'
    )
    erg = _kandidaten(html, "https://jobs.beispiel.de/stelle/7")
    basis = "https://jobs.beispiel.de"
    # (a) Reihenfolge: Text-Treffer (_BEWERBUNGSTEXT) vor Apply/Pfad
    assert erg[:2] == [f"{basis}/z", f"{basis}/t"]
    # (b) Treffer nur ueber exakten Text bzw. Pfad auf /apply
    assert erg[2:] == [f"{basis}/stelle/7/apply", f"{basis}/x", f"{basis}/y", f"{basis}/stelle/8/apply/"]
    assert f"{basis}/nichts" not in erg


def test_kandidaten_reihenfolge_ohne_doppelte():
    html = (
        '<a href="https://firma.softgarden.io/job/1">Stelle</a>'
        '<a href="/stelle/7/apply">Mehr</a>'
        '<a href="/jetzt">Jetzt bewerben</a>'
        '<a href="/jetzt">Jetzt bewerben</a>'
        '<a href="/stelle/7/apply">Apply</a>'
        '<a href="mailto:jobs@beispiel.de">Jetzt bewerben</a>'
    )
    assert _kandidaten(html, "https://jobs.beispiel.de/stelle/7") == [
        "https://jobs.beispiel.de/jetzt",
        "https://jobs.beispiel.de/stelle/7/apply",
        "https://firma.softgarden.io/job/1",
    ]


def test_bekannter_host_nur_als_host_nicht_im_query():
    html = '<a href="https://x.example/?r=jobs.lever.co">Mehr</a>'
    assert _kandidaten(html, "https://x.example/") == []


def test_doppelter_link_behaelt_die_beste_stufe():
    html = (
        '<a href="https://firma.softgarden.io/job/1">Stelle</a>'
        '<a href="/stelle/7/apply">Mehr</a>'
        '<a href="/andere/apply">Mehr</a>'
        '<a href="/stelle/7/apply">Jetzt bewerben</a>'
        '<a href="https://firma.softgarden.io/job/1">Apply</a>'
    )
    assert _kandidaten(html, "https://jobs.beispiel.de/stelle/7") == [
        "https://jobs.beispiel.de/stelle/7/apply",
        "https://firma.softgarden.io/job/1",
        "https://jobs.beispiel.de/andere/apply",
    ]


def test_kandidaten_ueberspringen_verbotene_hosts():
    """LinkedIn, StepStone und Indeed werden nie angefragt, auch nicht als Bewerbungslink und
    auch nicht in Unicode-Schreibweise (geprueft wird der Host, wie Chromium ihn anspricht)."""
    html = (
        '<a href="https://www.linkedin.com/jobs/view/1/apply">Jetzt bewerben</a>'
        '<a href="https://de.indeed.com/applystart?jk=1">Jetzt bewerben</a>'
        '<a href="https://www.stepstone.de/x/apply">Mehr</a>'
        '<a href="https://ｌｉｎｋｅｄｉｎ.com/apply">Apply</a>'
        '<a href="https://www.linkedin。com/apply">Apply</a>'
        '<a href="https://ſtepstone.de/apply">Apply</a>'
        '<a href="https://INDEED．com/apply">Apply</a>'
        '<a href="/stelle/7/apply">Mehr</a>'
    )
    assert _kandidaten(html, "https://jobs.beispiel.de/stelle/7") == [
        "https://jobs.beispiel.de/stelle/7/apply"
    ]
