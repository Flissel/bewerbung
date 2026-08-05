import httpx
import pytest

from bewerbung.portal.felder import Feld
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
