import httpx
import pytest

from bewerbung.portal.felder import Feld, felder_aus_html
from bewerbung.portal.freigabe import (
    FreigabeError,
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
    ursache = ausnahme.value.__cause__
    assert ursache is None or "GEHEIMER_TOKEN_ABC123" not in str(ursache)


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
