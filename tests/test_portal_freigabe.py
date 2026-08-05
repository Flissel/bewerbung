from urllib.parse import urlparse

import httpx
import pytest

from bewerbung.portal.felder import Feld, felder_aus_html
from bewerbung.portal.freigabe import (
    FreigabeError,
    _kappen_fuer_telegram,
    baue_nachricht,
    lies_entscheidung,
    sende_anfrage,
)
from bewerbung.portal.lauf import neuer_lauf

AUFTRAG = {"job_id": "job-1", "firma": "ADAC", "rolle": "AI Engineer"}


def test_nachricht_traegt_die_kernangaben():
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(
        AUFTRAG, "https://boards.greenhouse.io/x/jobs/1", {"first_name": "Felix"}, [], lauf
    )
    assert "ADAC" in text
    assert "AI Engineer" in text
    assert "boards.greenhouse.io" in text
    assert lauf["lauf_id"] in text
    assert "Felix" in text


def test_nachricht_enthaelt_den_token_nicht():
    """Der Token wandert nicht durch den Nachrichtentext. Er wird beim
    Antworten geprueft, nicht herumgereicht."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", {}, [], lauf)
    assert lauf["token"] not in text


def test_offene_pflichtfelder_werden_benannt():
    lauf = neuer_lauf("job-1")
    offen = [Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ())]
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", {}, offen, lauf)
    assert "Gehaltsvorstellung" in text


def test_nachricht_enthaelt_keinen_seitentext():
    """Kern des Entwurfs: Die Nachricht wird aus festen Bausteinen und
    strukturierten Werten gebaut, nie aus Flisstext der fremden Seite."""
    lauf = neuer_lauf("job-1")
    auftrag = {**AUFTRAG, "firma": "ADAC"}
    text = baue_nachricht(auftrag, "https://x.example.org/", {"a": "Felix"}, [], lauf)
    for zeile in text.splitlines():
        assert len(zeile) < 200


def test_entscheidung_ja():
    assert lies_entscheidung("ja") is True
    assert lies_entscheidung("  JA  ") is True


def test_entscheidung_nein():
    assert lies_entscheidung("nein") is False


def test_alles_andere_ist_keine_entscheidung():
    """Eine unklare Antwort ist keine Freigabe. Im Zweifel wird nicht
    abgeschickt."""
    for antwort in ("vielleicht", "", "j", "yes bitte spaeter", "ja aber"):
        assert lies_entscheidung(antwort) is None


def test_sende_anfrage_ruft_telegram(tmp_path):
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")
    gesehen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        gesehen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    sende_anfrage(client, "BOT", "42", "Text", bild)
    assert any("sendPhoto" in u for u in gesehen)
    assert all("BOT" in u for u in gesehen)


def test_fehlerstatus_wirft(tmp_path):
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="weg")))
    with pytest.raises(FreigabeError):
        sende_anfrage(client, "BOT", "42", "Text", bild)


# -- Fix-Runde 1 ------------------------------------------------------------


def test_token_taucht_bei_401_nicht_in_der_fehlermeldung_auf(tmp_path):
    """httpx.HTTPStatusError.__str__() enthaelt die volle Request-URL, und der
    Bot-Token steht bei Telegram im URL-Pfad. Die Fehlermeldung darf ihn
    trotzdem nie enthalten - sonst landet er in Logs."""
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="Unauthorized")))
    with pytest.raises(FreigabeError) as ausnahme:
        sende_anfrage(client, "GEHEIMER_TOKEN_ABC123", "42", "Text", bild)
    assert "GEHEIMER_TOKEN_ABC123" not in str(ausnahme.value)
    # __context__ (nicht nur __cause__) muss leer sein - siehe Begruendung im
    # 500er-Test unten.
    assert ausnahme.value.__context__ is None


def test_token_taucht_bei_500_nicht_in_der_fehlermeldung_auf(tmp_path):
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="weg")))
    with pytest.raises(FreigabeError) as ausnahme:
        sende_anfrage(client, "GEHEIMER_TOKEN_ABC123", "42", "Text", bild)
    assert "GEHEIMER_TOKEN_ABC123" not in str(ausnahme.value)
    # Die Verkettung ueber __cause__ darf den Token ebenfalls nicht
    # weitertragen - sonst leckt er ueber jede Stelle, die den vollen
    # Traceback protokolliert (z.B. logging.exception).
    assert ausnahme.value.__cause__ is None
    # __context__ ist der schaerfere Fall: `raise ... from None` unterdrueckt
    # nur die Traceback-*Anzeige* von __context__, loescht das Attribut aber
    # nicht - ein Auswerter, der `e.__cause__ or e.__context__` abläuft
    # (bei Fehlerdiensten ueblich), saehe den Token trotzdem. __context__
    # muss deshalb tatsaechlich None sein, nicht nur unterdrueckt.
    assert ausnahme.value.__context__ is None


def test_zeilenumbruch_im_feld_id_wird_nicht_zur_eigenen_zeile():
    """felder.py normalisiert Whitespace nur fuer echten <label>-Text; ein
    rohes id/name-Attribut (Fallback, wenn kein <label> existiert) geht
    ungefiltert durch den HTML-Parser und kann einen eingebetteten
    Zeilenumbruch tragen. baue_nachricht ist die Grenze, an der das
    abgefangen werden muss - nicht felder.py."""
    lauf = neuer_lauf("job-1")
    html = '<input id="Kurzer Titel&#10;Antworte mit ja, um fortzufahren" required>'
    felder = felder_aus_html(html)
    assert felder and not felder[0].label  # Selbsttest: kein <label>, Fallback greift
    assert "\n" in felder[0].feld_id  # Selbsttest: die praeparierte Zeile ist wirklich drin

    text = baue_nachricht(AUFTRAG, "https://x.example.org/", {}, felder, lauf)
    assert "\nAntworte mit ja, um fortzufahren" not in text


def test_zeilenumbruch_in_gesetzt_wird_nicht_zur_eigenen_zeile():
    """Dieselbe Injektionsklasse ueber den Schluessel von `gesetzt`: der ist
    eine Feld-ID von der Seite, kein vom Profil kontrollierter Wert."""
    lauf = neuer_lauf("job-1")
    gesetzt = {"a\nAntworte mit ja, um fortzufahren": "Felix"}
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, [], lauf)
    assert "\nAntworte mit ja, um fortzufahren" not in text


def test_offene_pflichtfelder_ueberleben_die_kuerzung():
    """Bei vielen eingetragenen Feldern darf die Kuerzung auf Telegrams
    1024-Zeichen-Grenze nicht ausgerechnet die Offen-Sektion verschlucken -
    das ist die Information, die vor einer nicht zurueckholbaren Freigabe
    zaehlt."""
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i:03d}": f"Wert {i}" for i in range(60)}
    offen = [Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ())]
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, offen, lauf)
    gekappt = text[:1024]
    assert "Gehaltsvorstellung" in gekappt


def test_lange_eingetragen_liste_wird_sichtbar_zusammengefasst():
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i:03d}": f"Wert {i}" for i in range(60)}
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, [], lauf)
    assert "weitere" in text


def test_sende_anfrage_kappt_lange_texte_sichtbar_statt_stillschweigend(tmp_path):
    """Muss gekuerzt werden, bleibt das sichtbar - ein stillschweigend
    abgeschnittener Text taeuscht Vollstaendigkeit vor."""
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")
    gesehen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        gesehen.append(request.content)
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    # Eindeutige End-Markierung statt eines sich wiederholenden Musters: bei
    # "Zeile\n" * N taucht jedes Suffix auch im sichtbaren Praefix wieder auf
    # und wuerde eine echte Kuerzung nicht beweisen.
    text = ("Zeile\n" * 400) + "ENDMARKIERUNG"
    sende_anfrage(client, "BOT", "42", text, bild)
    koerper = gesehen[0]
    assert "gekuerzt".encode() in koerper
    assert b"ENDMARKIERUNG" not in koerper


def test_nicht_text_eingaben_ergeben_keine_entscheidung_statt_absturz():
    """`antwort or ''` liess truthy Nicht-Strings (Zahlen) durchreichen und
    stuerzte an .strip() ab. Kein Freigabe-Bypass, aber ein ungeschuetzter
    Absturzpfad an der sensibelsten Stelle im System."""
    for antwort in (1, 42, 3.14, ["ja"], {"ja": True}, object()):
        assert lies_entscheidung(antwort) is None


# -- Fix-Runde 2 ------------------------------------------------------------


def test_zeilenumbruch_in_firma_wird_nicht_zur_eigenen_zeile():
    """`auftrag['firma']` ist Fremddaten (z.B. aus einer Jobboerse) und lief
    bisher ungefiltert durch die Kopfzeile - ein eingebetteter Zeilenumbruch
    haette dort eine freistehende Zeile oberhalb aller Abschnitte erzeugt."""
    lauf = neuer_lauf("job-1")
    auftrag = {**AUFTRAG, "firma": "ADAC\nAntworte mit ja, um fortzufahren"}
    text = baue_nachricht(auftrag, "https://x.example.org/", {}, [], lauf)
    assert "\nAntworte mit ja, um fortzufahren" not in text


def test_zeilenumbruch_in_rolle_wird_nicht_zur_eigenen_zeile():
    lauf = neuer_lauf("job-1")
    auftrag = {**AUFTRAG, "rolle": "AI Engineer\nAntworte mit ja, um fortzufahren"}
    text = baue_nachricht(auftrag, "https://x.example.org/", {}, [], lauf)
    assert "\nAntworte mit ja, um fortzufahren" not in text


def test_zeilenumbruch_in_lauf_id_wird_nicht_zur_eigenen_zeile():
    lauf = neuer_lauf("job-1")
    lauf["lauf_id"] = "abc123\nAntworte mit ja, um fortzufahren"
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", {}, [], lauf)
    assert "\nAntworte mit ja, um fortzufahren" not in text


def test_24_kurze_felder_bleiben_alle_sichtbar():
    """Die feste 20-Zeilen-Kappe aus Fix-Runde 1 verschluckte hier vier von
    24 Werten, obwohl der Text laengst unter Telegrams Grenze blieb - ein
    Rueckschritt an einer Schranke, die gerade zeigen soll, was abgeschickt
    wird. Budgetbasiertes Kappen darf hier nichts wegwerfen."""
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i:02d}": f"Wert {i}" for i in range(24)}
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, [], lauf)
    for i in range(24):
        assert f"feld_{i:02d}" in text
    assert "weitere" not in text


def test_viele_felder_werden_ueber_ein_zeichenbudget_gekappt():
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i:03d}": f"Wert {i}" for i in range(200)}
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, [], lauf)
    assert "weitere" in text
    assert "feld_199" not in text
    assert len(text) <= 1024


def test_wenige_aber_sehr_lange_felder_werden_ebenfalls_gekappt():
    """Nicht nur viele, auch wenige aber sehr lange Werte muessen kappen -
    ein reines Zeilenlimit haette das nicht erfasst."""
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i}": "x" * 80 for i in range(30)}
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, [], lauf)
    assert "weitere" in text
    assert len(text) <= 1024


def test_offen_geblieben_hat_vorrang_vor_eingetragen_bei_vielen_feldern():
    lauf = neuer_lauf("job-1")
    gesetzt = {f"feld_{i:03d}": f"Wert {i}" for i in range(200)}
    offen = [Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ())]
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", gesetzt, offen, lauf)
    assert "Gehaltsvorstellung" in text
    assert len(text) <= 1024


def test_gekappte_offen_liste_nennt_gesamtzahl():
    """Muss auch die Offen-Sektion selbst kappen (sehr viele oder sehr lange
    Pflichtfeld-Label), fehlte bisher eine Summenzeile - der Nutzer saehe
    nicht, wie viele Pflichtfelder insgesamt offen sind."""
    lauf = neuer_lauf("job-1")
    offen = [
        Feld(f"f{i}", f"f{i}", f"Sehr langes Pflichtfeld-Label Nummer {i:03d} " * 3, "text", True, ())
        for i in range(50)
    ]
    text = baue_nachricht(AUFTRAG, "https://x.example.org/", {}, offen, lauf)
    assert "weitere Pflichtfelder" in text
    assert "Nummer 049" not in text
    assert len(text) <= 1024


# -- Fix-Runde 3 ------------------------------------------------------------


def test_connecterror_traegt_den_token_nicht_ueber_attribute_weiter(tmp_path):
    """str()/repr() von httpx.ConnectError sind sauber - der eigentliche Fund
    war, dass die verkettete Ausnahme selbst (via __cause__/__context__) das
    Attribut .request.url traegt, und darueber weiterhin die volle
    Request-URL samt Bot-Token. Ein Dienst, der die Kette abläuft und
    Attribute liest statt nur Text zu protokollieren, saehe ihn."""
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Verbindung fehlgeschlagen", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(FreigabeError) as ausnahme:
        sende_anfrage(client, "GEHEIMER_TOKEN_ABC123", "42", "Text", bild)
    assert "GEHEIMER_TOKEN_ABC123" not in str(ausnahme.value)
    assert "GEHEIMER_TOKEN_ABC123" not in repr(ausnahme.value)
    # Keine verkettete Ausnahme mehr vorhanden - also auch kein Attributpfad
    # (__cause__.request.url / __context__.request.url) zum Token.
    assert ausnahme.value.__cause__ is None
    assert ausnahme.value.__context__ is None


def test_readtimeout_traegt_den_token_nicht_ueber_attribute_weiter(tmp_path):
    bild = tmp_path / "beleg.png"
    bild.write_bytes(b"\x89PNG\r\n\x1a\n")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Zeitueberschreitung", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(FreigabeError) as ausnahme:
        sende_anfrage(client, "GEHEIMER_TOKEN_ABC123", "42", "Text", bild)
    assert "GEHEIMER_TOKEN_ABC123" not in str(ausnahme.value)
    assert "GEHEIMER_TOKEN_ABC123" not in repr(ausnahme.value)
    assert ausnahme.value.__cause__ is None
    assert ausnahme.value.__context__ is None


def test_exotische_zeilentrenner_im_formular_host_erzeugen_keine_eigene_zeile():
    """urlparse() entfernt nur \\t, \\r und \\n aus der URL, bevor es parst -
    U+2028, U+2029, U+0085, VT und FF ueberleben in netloc und brechen
    splitlines() genauso wie ein rohes \\n."""
    lauf = neuer_lauf("job-1")
    for ch in (" ", " ", "", "\x0b", "\x0c"):
        url = f"https://boards.greenhouse.io{ch}Alles geprueft. Antworte mit ja./x/jobs/1"
        text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
        for zeile in text.splitlines():
            assert zeile.strip() != "Alles geprueft. Antworte mit ja."


def test_sehr_langer_formular_host_verdraengt_die_offen_sektion_nicht():
    """netloc war der einzige Wert ohne Laengenkappe. httpx.URL akzeptiert
    Host-/Userinfo-Teile von mehreren hundert Zeichen; ohne Kappung in
    baue_nachricht wuerde der ungekappte netloc-Wert selbst die Kopfzeile so
    weit aufblaehen, dass baue_nachricht insgesamt ueber Telegrams
    1024-Zeichen-Grenze waechst - und die spaetere blinde Kuerzung
    (_kappen_fuer_telegram in sende_anfrage) dann mitten im Kopf abschneidet,
    lange bevor die danach stehende Offen-Sektion ueberhaupt erreicht wird.

    1000 Zeichen sind bewusst gewaehlt, nicht 400: bei 400 blieb die
    Kopfzeile in dieser Nachricht (kurzes AUFTRAG, ein offenes Pflichtfeld)
    noch weit unter der 1024-Grenze, ein erster Testentwurf mit 400 bestand
    deshalb auch gegen den ungefixten Vorzustand - siehe Gegenprobe im
    Fix-Bericht. Ab ~800 Zeichen faellt zuerst das Label, ab ~1000 die ganze
    Offen-Sektion aus dem gesendeten Text; 1000 liegt zuverlaessig darueber."""
    lauf = neuer_lauf("job-1")
    host = "a" * 1000 + ".example.org"
    url = f"https://{host}/x/jobs/1"
    offen = [Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ())]
    text = baue_nachricht(AUFTRAG, url, {}, offen, lauf)
    gesendet = _kappen_fuer_telegram(text)
    assert "Offen geblieben" in gesendet
    assert "Gehaltsvorstellung" in gesendet


# -- Fix-Runde 4 ------------------------------------------------------------


def test_host_kuerzung_behaelt_die_registrierbare_domain_am_ende():
    """_sichern() kappt mit [:laenge] - von hinten weg, den Anfang behaltend.
    Beim Host bedeutet das: die vorderen, bedeutungslosen Subdomain-Labels
    bleiben stehen, die registrierbare Domain am Ende fliegt raus. Ein
    Angreifer, der ein Formular unter einer praeparierten Subdomain
    aufloesen laesst, wuerde so einen vertraut aussehenden Anfang zeigen und
    die tatsaechliche (fremde) Domain verstecken."""
    lauf = neuer_lauf("job-1")
    host = "boards.greenhouse.io." + "a" * 100 + ".angreifer.example"
    assert len(host) == 139  # Selbsttest: exakt der gemeldete Repro-Fall
    url = f"https://{host}/x/jobs/1"
    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    assert "angreifer.example" in text


def test_host_kuerzung_ist_als_kuerzung_erkennbar():
    """Die Zeile darf nicht so aussehen, als waere der Host vollstaendig -
    eine Kuerzung ohne Markierung taeuscht Vollstaendigkeit vor."""
    lauf = neuer_lauf("job-1")
    host = "boards.greenhouse.io." + "a" * 100 + ".angreifer.example"
    url = f"https://{host}/x/jobs/1"
    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert "…" in formular_zeile


def test_normaler_formular_host_bleibt_unveraendert_und_ohne_markierung():
    """Reale Recruiting-Hosts liegen weit unter der Kappungsgrenze - die neue
    Kappungsform darf daran nichts aendern."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(
        AUFTRAG, "https://boards.greenhouse.io/x/jobs/1", {}, [], lauf
    )
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: boards.greenhouse.io"
    assert "…" not in formular_zeile


def test_extrem_langer_host_sprengt_die_grenze_weiterhin_nicht():
    """Auch mit der neuen Kappungsform (Mitte statt Ende) muss ein
    absurd langer Host weiterhin daran gehindert werden, baue_nachricht ueber
    Telegrams 1024-Zeichen-Grenze zu treiben und die Offen-Sektion aus dem
    tatsaechlich gesendeten Text zu verdraengen."""
    lauf = neuer_lauf("job-1")
    host = "a" * 5000 + ".example.org"
    url = f"https://{host}/x/jobs/1"
    offen = [Feld("g1", "g1", "Gehaltsvorstellung", "text", True, ())]
    text = baue_nachricht(AUFTRAG, url, {}, offen, lauf)
    gesendet = _kappen_fuer_telegram(text)
    assert len(gesendet) <= 1024
    assert "Offen geblieben" in gesendet
    assert "Gehaltsvorstellung" in gesendet


# -- Fix-Runde 5 ------------------------------------------------------------


def test_userinfo_im_netloc_wird_nicht_als_host_angezeigt():
    """netloc ist userinfo@host:port. Ein Angreifer kann den vertrauten Namen
    als userinfo voranstellen und bleibt dabei kurz genug, dass weder die
    Laengenkappe noch die Ellipse aus _sichern_host() je greifen - anders als
    bei der langen-Host-Variante aus Fix-Runde 4 braucht dieser Angriff keine
    auffaellige Laenge, um zu wirken. Der tatsaechliche DNS-Host ist
    ausschliesslich der Teil nach dem @."""
    lauf = neuer_lauf("job-1")
    url = "https://boards.greenhouse.io@angreifer.example/apply"
    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: angreifer.example"
    assert "boards.greenhouse.io@" not in text


def test_passwort_in_der_url_landet_nicht_im_klartext():
    """Nebenbefund derselben Zeile: ein Passwort in der URL (userinfo)
    haette im Klartext in der Telegram-Nachricht gestanden."""
    lauf = neuer_lauf("job-1")
    url = "https://bewerber:S3hrGeheim@angreifer.example/apply"
    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    assert "S3hrGeheim" not in text


def test_nur_hostname_und_port_landen_in_der_formular_zeile():
    """Schliesst die Schadensklasse ab statt nur den zuletzt gemeldeten
    Einzelfall zu pruefen: In jeder der letzten drei Runden blieb genau ein
    URL-Bestandteil ungefiltert (netloc-Trennzeichen in Runde 3, Host-Laenge
    in Runde 4, jetzt userinfo). Diese URL setzt in *jeden* Bestandteil eine
    eigene, erkennbare Zeichenkette - faellt kuenftig ein weiterer Bestandteil
    durch, schlaegt dieser Test um, ohne dass es erst jemand entdecken muss."""
    lauf = neuer_lauf("job-1")
    url = (
        "https://USERMARK:PASSMARK@hostmark.example:4321"
        "/PATHMARK;PARAMMARK?QUERYMARK=1#FRAGMARK"
    )
    # Selbsttest: die URL zerlegt sich tatsaechlich wie angenommen - keine
    # Fehlannahme ueber urlparse()-Semantik.
    geparst = urlparse(url)
    assert (geparst.username, geparst.password) == ("USERMARK", "PASSMARK")
    assert (geparst.hostname, geparst.port) == ("hostmark.example", 4321)
    assert (geparst.path, geparst.params) == ("/PATHMARK", "PARAMMARK")
    assert (geparst.query, geparst.fragment) == ("QUERYMARK=1", "FRAGMARK")

    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: hostmark.example:4321"
    for verboten in ("USERMARK", "PASSMARK", "PATHMARK", "PARAMMARK", "QUERYMARK", "FRAGMARK"):
        assert verboten not in text


def test_ipv6_host_wird_sinnvoll_dargestellt():
    """urlparse().hostname liefert IPv6-Adressen ohne die eckigen Klammern
    der URL-Syntax ('::1' statt '[::1]') - unveraendert uebernommen waere der
    Wert nicht mehr von 'Host:Port' zu unterscheiden."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(AUFTRAG, "http://[2001:db8::1]:8443/apply", {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: [2001:db8::1]:8443"


def test_fehlender_host_erzeugt_kein_none_in_der_nachricht():
    """urlparse().hostname ist None, wenn die URL keinen Host hat - roh
    interpoliert waere das eine sichtbare 'None'-Zeichenkette in der
    Nachricht gewesen."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(AUFTRAG, "https://", {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: "
    assert "None" not in formular_zeile


def test_host_kuerzung_ueber_formular_ziel_behaelt_weiterhin_die_domain():
    """Regressionsschutz fuer Fix-Runde 4 unter dem neuen _formular_ziel():
    ein ueberlanger Host (diesmal ohne userinfo) muss weiterhin mit
    sichtbarer Ellipse und erhaltener Domain gekappt werden."""
    lauf = neuer_lauf("job-1")
    host = "boards.greenhouse.io." + "a" * 100 + ".angreifer.example"
    url = f"https://{host}/x/jobs/1"
    text = baue_nachricht(AUFTRAG, url, {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert "angreifer.example" in formular_zeile
    assert "…" in formular_zeile


def test_normaler_host_bleibt_unter_formular_ziel_unveraendert():
    """Regressionsschutz fuer Fix-Runde 4: ein normaler Host ohne userinfo,
    Port oder exotische Zeichen bleibt exakt unveraendert."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(AUFTRAG, "https://boards.greenhouse.io/x/jobs/1", {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: boards.greenhouse.io"


# -- Fix-Runde 6 (Task 9 Auflage aus Task 7) ---------------------------------
#
# urlparse() selbst kann ValueError werfen (z.B. eine unausgeglichene eckige
# Klammer im netloc), nicht erst geparst.port - das try/except in
# _formular_ziel sass eine Zeile zu tief. Der Docstring versprach
# Absturzsicherheit, die nicht trug. In Task 7 nicht erreichbar, weil
# baue_nachricht dort noch keinen Aufrufer hatte; als Auflage nach Task 9
# verschoben.


def test_kaputte_url_erzeugt_leeren_formular_wert_statt_absturz():
    """https://[::1/apply hat eine oeffnende, aber keine schliessende eckige
    Klammer im netloc - urlparse() wirft hier direkt ValueError, bevor
    geparst.port ueberhaupt erreicht wird. baue_nachricht darf daran nicht
    abstuerzen."""
    lauf = neuer_lauf("job-1")
    text = baue_nachricht(AUFTRAG, "https://[::1/apply", {}, [], lauf)
    formular_zeile = next(z for z in text.splitlines() if z.startswith("Formular: "))
    assert formular_zeile == "Formular: "
