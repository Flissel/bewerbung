import pytest

from bewerbung.portal.browser import (
    AnmeldungNoetig,
    BrowserError,
    CaptchaGefunden,
    fuelle_seite,
    pruefe_hindernisse,
    sende_ab,
)
from bewerbung.portal.felder import Feld
from bewerbung.portal.lauf import neuer_lauf


class _WirftImmer:
    """Attributzugriff wirft immer. Beweist, dass eine Pruefung wirklich vor
    jedem Browserzugriff greift: Kommt dieses Objekt ueberhaupt an eine
    Attributsuche, ist das schon der Fehler - unabhaengig davon, was danach
    passiert waere."""

    def __getattr__(self, name):
        raise AssertionError(
            f"page.{name} wurde angefasst, obwohl die Pruefung vorher haette blocken muessen"
        )


class _FakeKnopf:
    def __init__(self):
        self.geklickt = False

    def click(self):
        self.geklickt = True


class _FakePage:
    """Minimale funktionierende Seite fuer den Erfolgspfad: liefert einen
    Absenden-Knopf und zeichnet auf, ob er geklickt wurde. `url` steht unter
    demselben Host, der in den Tests als `erwarteter_host` uebergeben wird
    ("boards.greenhouse.io")."""

    def __init__(self):
        self.knopf = _FakeKnopf()
        self.url = "https://boards.greenhouse.io/x/jobs/1/apply"

    def query_selector(self, selector):
        if selector == "button[type=submit], input[type=submit]":
            return self.knopf
        return None


class _PageMitUrl:
    """Wie _FakePage, aber mit frei einstellbarer .url - fuer Faelle, in
    denen urlparse(...).hostname selbst leer wird (about:blank, reiner Text
    ohne Schema, file:// ohne Host, ...)."""

    def __init__(self, url):
        self.knopf = _FakeKnopf()
        self.url = url

    def query_selector(self, selector):
        if selector == "button[type=submit], input[type=submit]":
            return self.knopf
        return None


class _PageAnhandererHost:
    """Wie _FakePage, aber unter einem anderen Host als dem, der in der
    Freigabe-Nachricht gezeigt wurde - simuliert eine Navigation zwischen
    Freigabe und Klick."""

    def __init__(self):
        self.knopf = _FakeKnopf()
        self.url = "https://angreifer.example/apply"

    def query_selector(self, selector):
        if selector == "button[type=submit], input[type=submit]":
            return self.knopf
        return None


class _PageUrlWirft:
    """page.url wirft schon beim Lesen - so wie ein echter Playwright-Fehler
    waehrend einer Navigation. Sondierung darf nie erreicht werden: die
    Host-Bindung muss vorher blocken."""

    @property
    def url(self):
        raise RuntimeError("URL nicht verfuegbar")

    def query_selector(self, selector):
        raise AssertionError(
            "Knopf-Suche wurde erreicht, obwohl die Host-Pruefung vorher haette blocken muessen"
        )


class _PageSondierungWirft:
    """query_selector wirft schon bei der Sondierung (#id vorhanden?) - so
    wie es ein echter Playwright-Fehler (z.B. Timeout, Navigation waehrend
    der Abfrage) koennte. `url` steht auf demselben Host wie `_FakePage`,
    damit der zugehoerige Test wirklich die Knopf-Sondierung prueft und nicht
    schon vorher an der Host-Bindung scheitert."""

    url = "https://boards.greenhouse.io/x/jobs/1/apply"

    def query_selector(self, selector):
        raise RuntimeError("Sondierung fehlgeschlagen")


class _AufzeichnendePage:
    """Zeichnet auf, mit welchem Selektor und Wert fuellende Methoden
    aufgerufen wurden. query_selector liefert immer None, damit fuelle_seite
    den name-basierten Wähler nimmt - genau der Pfad der Injektionsluecke."""

    def __init__(self):
        self.aufrufe: list[tuple[str, str, str]] = []

    def query_selector(self, selector):
        return None

    def fill(self, selector, wert):
        self.aufrufe.append(("fill", selector, wert))

    def set_input_files(self, selector, wert):
        self.aufrufe.append(("set_input_files", selector, wert))

    def select_option(self, selector, label):
        self.aufrufe.append(("select_option", selector, label))


class _SondierungAufzeichnendePage:
    """Zeichnet jeden an query_selector uebergebenen Wähler auf. Liefert
    immer None (kein Treffer), damit der Aufrufer trotzdem weiterlaeuft -
    fuer diesen Test zaehlt nur, WELCHER Wähler zur Sondierung gebaut wurde."""

    def __init__(self):
        self.sondierte: list[str] = []

    def query_selector(self, selector):
        self.sondierte.append(selector)
        return None

    def fill(self, selector, wert):
        pass

    def set_input_files(self, selector, wert):
        pass

    def select_option(self, selector, label):
        pass


class _KnopfWirftBeimKlick:
    """Der Knopf wird gefunden, aber click() wirft - so wie ein echter
    Playwright-Fehler, wenn die Seite waehrend des Klicks navigiert. Zaehlt
    mit, wie oft tatsaechlich geklickt wurde."""

    def __init__(self):
        self.klicks = 0

    def click(self):
        self.klicks += 1
        raise RuntimeError("Navigation unterbrach den Klick")


class _PageMitKnopf:
    """Liefert fuer den Absenden-Selektor immer denselben (ggf. werfenden)
    Knopf. `url` steht auf demselben Host wie `_FakePage`, damit der
    zugehoerige Test die Klick-Ausnahme prueft und nicht schon vorher an der
    Host-Bindung scheitert."""

    def __init__(self, knopf):
        self._knopf = knopf
        self.url = "https://boards.greenhouse.io/x/jobs/1/apply"

    def query_selector(self, selector):
        if selector == "button[type=submit], input[type=submit]":
            return self._knopf
        return None


def test_captcha_wird_erkannt():
    """Wird nie geloest. Ein CAPTCHA ist die ausdrueckliche Aussage der Seite,
    dass hier ein Mensch handeln soll."""
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse('<div class="g-recaptcha" data-sitekey="abc"></div>')


def test_hcaptcha_wird_erkannt():
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse('<script src="https://hcaptcha.com/1/api.js"></script>')


def test_anmeldewand_wird_erkannt():
    with pytest.raises(AnmeldungNoetig):
        pruefe_hindernisse('<form><input type="password" name="pass"></form>')


def test_normale_seite_geht_durch():
    pruefe_hindernisse('<form><input type="text" name="first_name"></form>')


def test_absenden_ohne_gueltigen_token_wirft():
    lauf = neuer_lauf("job-1")
    with pytest.raises(BrowserError):
        sende_ab(None, lauf, lauf["lauf_id"], "falscher-token", "boards.greenhouse.io")


def test_absenden_mit_token_eines_anderen_laufs_wirft():
    a, b = neuer_lauf("job-1"), neuer_lauf("job-2")
    with pytest.raises(BrowserError):
        sende_ab(None, a, a["lauf_id"], b["token"], "boards.greenhouse.io")


def test_absenden_eines_schon_abgeschickten_laufs_wirft():
    """Kein zweiter Versuch. Eine doppelt eingereichte Bewerbung ist schlimmer
    als eine ungewisse."""
    lauf = {**neuer_lauf("job-1"), "status": "abgeschickt"}
    with pytest.raises(BrowserError):
        sende_ab(None, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")


# -- Fix-Runde 1 -------------------------------------------------------------
#
# Sieben belegte Luecken in der letzten Schranke vor einer nicht zurueck-
# holbaren Handlung: I1 (leerer Token), I2 (Statusvergleich nicht robust),
# I3 (Status wird nicht zurueckgeschrieben), I4 (CAPTCHA-Erkennungsluecken),
# I5 (Passwortfeld-Erkennungsluecken), I6 (Sondierung ausserhalb try) sowie
# eine Waehler-Injektion ueber das name-Attribut.


# I1 - Ein leerer Token darf nicht durchgehen, auch wenn Kennung und Token
# beide leer sind und "zufaellig" zueinander passen. Die letzte Schranke darf
# sich nicht auf die Schreibvalidierung stromaufwaerts (append_lauf) verlassen
# - read_laeufe liest eine solche Zeile ungeprueft zurueck.
def test_absenden_mit_leerer_kennung_und_leerem_token_wirft():
    lauf = {**neuer_lauf("job-1"), "lauf_id": "", "token": ""}
    with pytest.raises(BrowserError):
        sende_ab(_WirftImmer(), lauf, "", "", "boards.greenhouse.io")


def test_absenden_mit_nur_leerem_token_wirft():
    lauf = neuer_lauf("job-1")
    lauf["token"] = ""
    with pytest.raises(BrowserError):
        sende_ab(
            _WirftImmer(),
            {**lauf, "status": "wartet_auf_freigabe"},
            lauf["lauf_id"],
            "",
            "boards.greenhouse.io",
        )


# I2 - Der Statusvergleich muss normalisiert und gegen die Positivliste
# pruefen, nicht nur den einen verbotenen Wert "abgeschickt" ausschliessen.
# Insbesondere verworfene und angehaltene Laeufe duerfen nie abgesendet
# werden, selbst mit gueltigem Kennung/Token-Paar.
@pytest.mark.parametrize(
    "status",
    ["Abgeschickt", "ABGESCHICKT", "abgeschickt ", "verworfen", "angehalten", "offen", ""],
)
def test_absenden_bei_nicht_absendbarem_status_wirft(status):
    lauf = {**neuer_lauf("job-1"), "status": status}
    with pytest.raises(BrowserError):
        sende_ab(_WirftImmer(), lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")


# I3 - Nach einem erfolgreichen Klick muss sende_ab den Status im uebergebenen
# Dict selbst auf "abgeschickt" setzen. Sonst haengt die Zusage "wird nie
# wiederholt" an einem Aufrufer, den es noch gar nicht gibt.
def test_absenden_setzt_status_zurueck_und_verhindert_zweiten_versuch():
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    seite = _FakePage()

    sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")

    assert seite.knopf.geklickt is True
    assert lauf["status"] == "abgeschickt"

    with pytest.raises(BrowserError):
        sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")


# I4 - CAPTCHA-Erkennungsluecken: reCAPTCHA Enterprise, rein inline
# eingebundenes reCAPTCHA v3 (kein sichtbares Widget, nur der JS-Aufruf) und
# ein alleinstehendes hCaptcha-Widget mit Bindestrich in der Klasse.
def test_recaptcha_enterprise_wird_erkannt():
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse(
            '<script src="https://www.google.com/recaptcha/enterprise.js?render=KEY"></script>'
        )


def test_recaptcha_v3_inline_wird_erkannt():
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse("<script>grecaptcha.execute('KEY', {action: 'submit'});</script>")


def test_h_captcha_widget_mit_bindestrich_wird_erkannt():
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse('<div class="h-captcha" data-sitekey="x"></div>')


def test_reiner_fliesstext_ueber_captcha_loest_nichts_aus():
    """Gegenrichtung zu I4: Ein Datenschutzhinweis, der reCAPTCHA nur in
    Prosa erwaehnt, ist kein Hindernis - es gibt keine tatsaechliche
    Einbindung, die man ansehen oder umgehen muesste."""
    pruefe_hindernisse(
        "<p>Diese Seite verwendet zum Schutz vor Spam eine reCAPTCHA-Pruefung "
        "von Google. Es gelten die Datenschutzbestimmungen von Google.</p>"
    )


# I5 - Passwortfeld-Erkennungsluecken: type ohne Anfuehrungszeichen und
# Leerzeichen um das Gleichheitszeichen sind beide HTML-legal.
def test_passwortfeld_ohne_anfuehrungszeichen_wird_erkannt():
    with pytest.raises(AnmeldungNoetig):
        pruefe_hindernisse('<form><input type=password name="pass"></form>')


def test_passwortfeld_mit_leerzeichen_um_gleichheitszeichen_wird_erkannt():
    with pytest.raises(AnmeldungNoetig):
        pruefe_hindernisse('<form><input type = "password" name="pass"></form>')


def test_reiner_fliesstext_ueber_passwort_loest_nichts_aus():
    """Gegenrichtung zu I5: Blosser Fliesstext, der 'Passwort' erwaehnt, ist
    kein Anmeldefeld - es gibt kein tatsaechliches Eingabefeld, ueber das man
    sich anmelden koennte."""
    pruefe_hindernisse("<p>Bitte waehlen Sie beim Registrieren ein sicheres Passwort.</p>")


# -- Fix-Runde 2 --------------------------------------------------------------
#
# 1 (Critical) - felder_aus_html() verwirft jedes Feld ganz ohne id UND ohne
# name (felder.py, _merke). Der Fallback-Regex faengt genau diese Faelle auf,
# ohne die in Fix-Runde 1 gewonnene Eigenschaft zu verlieren, dass ein
# Passwortfeld als reiner <script>-String nicht auslöst.
@pytest.mark.parametrize(
    "html",
    [
        # SPA-Login: nur placeholder, kein id/name.
        '<form><input type="password" placeholder="Passwort"></form>',
        # React-artiger controlled input: nur class, kein id/name.
        '<form><input type="password" class="MuiInputBase-input css-abc123"></form>',
        # Nur ueber autocomplete als Passwortfeld erkennbar, kein id/name.
        '<form><input type="password" autocomplete="current-password"></form>',
    ],
)
def test_passwortfeld_ohne_id_und_name_wird_erkannt(html):
    with pytest.raises(AnmeldungNoetig):
        pruefe_hindernisse(html)


def test_passwortfeld_in_script_string_loest_weiterhin_nicht_aus():
    """Muss aus Fix-Runde 1 erhalten bleiben: ein Passwortfeld, das nur als
    JS-String innerhalb eines <script>-Blocks vorkommt (z.B. Template-Code),
    ist kein echtes Feld auf der Seite. Weder felder_aus_html() noch der
    neue Fallback-Regex duerfen darauf anspringen."""
    html = "<script>document.write('<input type=\"password\" name=\"pw\">');</script>"
    pruefe_hindernisse(html)


# 3 (Important) - dieselbe Sondierung wie I6, nur in sende_ab statt
# fuelle_seite: page.query_selector() fuer den Absenden-Knopf lag ausserhalb
# jedes try. Wirft sie, muss ein BrowserError daraus werden, keine rohe
# Playwright-Ausnahme - und der Lauf bleibt absendbar, weil klar ist, dass
# noch nichts geklickt wurde.
def test_werfende_knopfsuche_in_sende_ab_wird_zu_browsererror():
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    with pytest.raises(BrowserError):
        sende_ab(_PageSondierungWirft(), lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")
    assert lauf["status"] == "wartet_auf_freigabe"


# 2 (Important) - click() wirft haeufig gerade WEIL die Seite waehrenddessen
# navigiert. Der Klick kann also bereits abgesetzt sein - "wird nie
# wiederholt" darf sich in diesem Fall nicht auf "war schon abgeschickt"
# verlassen (das waere falsch behauptet) und auch nicht stillschweigend
# wieder freigeben (das waere die Doppeleinreichung, gegen die I3 existiert).
# Der neue Status "ungewiss" haelt die Mitte: nicht absendbar, aber auch
# nicht als abgeschickt behauptet.
def test_click_wirft_setzt_ungewiss_und_verhindert_wiederholung():
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    knopf = _KnopfWirftBeimKlick()
    seite = _PageMitKnopf(knopf)

    with pytest.raises(BrowserError):
        sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")

    assert knopf.klicks == 1
    assert lauf["status"] == "ungewiss"

    # Ein zweiter Versuch darf den Browser gar nicht mehr anfassen - die
    # Statuspruefung muss vorher blocken, _WirftImmer beweist das.
    with pytest.raises(BrowserError):
        sende_ab(_WirftImmer(), lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")

    assert knopf.klicks == 1


# I6 - Die Sondierung (#id vorhanden?) ist selbst ein Browserzugriff und muss
# im try-Block liegen: Wirft sie, muss ein BrowserError daraus werden, keine
# rohe Playwright-Ausnahme.
def test_fehlschlagende_sondierung_wird_zu_browsererror():
    feld = Feld(feld_id="first_name", name="first_name", label="", typ="text", pflicht=True, optionen=())
    with pytest.raises(BrowserError):
        fuelle_seite(_PageSondierungWirft(), [feld], {"first_name": "Ada"})


# Waehler-Injektion ueber das name-Attribut - die Seite kontrolliert diesen
# Wert. Unmaskiert liesse sich per name="x'], [name='account_password" aus
# dem eigentlichen Selektor ausbrechen und ein zweites Feld (z.B. ein
# Passwortfeld) mittreffen.
def test_name_attribut_wird_fuer_den_waehler_escaped():
    boesartiger_name = "x'], [name='account_password"
    feld = Feld(
        feld_id="feld1",
        name=boesartiger_name,
        label="",
        typ="text",
        pflicht=False,
        optionen=(),
    )
    seite = _AufzeichnendePage()

    fuelle_seite(seite, [feld], {"feld1": "wert"})

    assert len(seite.aufrufe) == 1
    art, waehler, wert = seite.aufrufe[0]
    assert art == "fill"
    assert wert == "wert"
    # Der escapte Wähler bleibt EIN Attributselektor: kein unmaskiertes
    # "'], [name='" kommt darin vor, das den Selektor aufspalten wuerde.
    assert "'], [name='" not in waehler
    assert waehler == "[name='x\\'], [name=\\'account_password']"


# Zusatzfund waehrend der Umsetzung: dieselbe Injektionsklasse steckte auch
# in der Sondierung `#{feld_id}` - feld_id stammt ebenso aus Seiteninhalt
# (id- oder name-Attribut, felder.py) wie der name-Wert. Ein Komma im
# id-Attribut waere als Selektor-Listentrenner gelesen worden. Behoben mit
# derselben Wähler-Form und Maskierung wie beim name-Attribut.
def test_id_wert_wird_fuer_die_sondierung_escaped():
    boesartige_id = "foo', [name='account_password"
    feld = Feld(
        feld_id=boesartige_id,
        name="first_name",
        label="",
        typ="text",
        pflicht=False,
        optionen=(),
    )
    seite = _SondierungAufzeichnendePage()

    fuelle_seite(seite, [feld], {boesartige_id: "wert"})

    assert len(seite.sondierte) == 1
    sondierter_waehler = seite.sondierte[0]
    assert "'], [name='" not in sondierter_waehler
    assert sondierter_waehler == "[id='foo\\', [name=\\'account_password']"


# -- Fix-Runde 3 (Task 9 Auflage aus Task 7) ---------------------------------
#
# Der wertvollste in Task 7 park gebliebene Befund: der in der Freigabe-
# Nachricht gezeigte Host war an nichts gebunden. Fuenf Fix-Runden dort
# haerteten, WIE der Host dargestellt wird - keine pruefte, OB er noch die
# Seite ist, auf der geklickt wird. sende_ab bekommt jetzt zusaetzlich den
# Hostnamen, der in der Freigabe-Nachricht stand, und bindet ihn an
# page.url zum Zeitpunkt des Klicks.


def test_absenden_mit_gleichem_host_geht_durch():
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    seite = _FakePage()

    sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")

    assert seite.knopf.geklickt is True
    assert lauf["status"] == "abgeschickt"


def test_absenden_bei_anderem_host_wirft_und_klickt_nicht():
    """Zwischen dem Absenden der Freigabe-Anfrage und dem Klick kann die
    Seite navigiert sein (Redirect, Zwischenseite, ein zweiter Lauf im
    selben Browser). Der Mensch hat einen bestimmten Host freigegeben - auf
    einem anderen darf nicht geklickt werden, selbst mit gueltigem
    Kennung/Token-Paar."""
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    seite = _PageAnhandererHost()

    with pytest.raises(BrowserError):
        sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")

    assert seite.knopf.geklickt is False
    assert lauf["status"] == "wartet_auf_freigabe"


def test_absenden_mit_unlesbarer_seiten_url_wirft():
    """page.url kann selbst beim Lesen scheitern (z.B. waehrend einer
    Navigation). Das darf nie stillschweigend als 'passt schon' gewertet
    werden - fail closed wie ueberall sonst in dieser Schranke."""
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    with pytest.raises(BrowserError):
        sende_ab(_PageUrlWirft(), lauf, lauf["lauf_id"], lauf["token"], "boards.greenhouse.io")
    assert lauf["status"] == "wartet_auf_freigabe"


# -- Fix-Runde 1 (Review-Befund Important 2 auf die Host-Bindung) -----------
#
# (tatsaechlicher_host or "") != (erwarteter_host or "").strip() ist wahr-
# gleich, wenn BEIDE Seiten leer werden - und genau das ist real erreichbar:
# _formular_ziel liefert fuer eine kaputte URL (Auflage 1 aus Task 7) "", und
# ein kuenftiger Aufrufer, der den Host aus derselben URL ableitet, wuerde
# dann "" durchreichen. Ein leerer erwarteter Host muss IMMER abweisen, egal
# was page.url ergibt - auch wenn urlparse(page.url).hostname ebenfalls leer
# ist.


@pytest.mark.parametrize("erwarteter_host", ["", "   ", None])
@pytest.mark.parametrize(
    "seiten_url",
    ["about:blank", "", "nur-text", "file:///C:/tmp/apply.html"],
)
def test_absenden_mit_leerem_erwarteten_host_wirft_immer(erwarteter_host, seiten_url):
    lauf = {**neuer_lauf("job-1"), "status": "wartet_auf_freigabe"}
    seite = _PageMitUrl(seiten_url)

    with pytest.raises(BrowserError):
        sende_ab(seite, lauf, lauf["lauf_id"], lauf["token"], erwarteter_host)

    assert seite.knopf.geklickt is False
    assert lauf["status"] == "wartet_auf_freigabe"
