import json

import pytest

from bewerbung.portal.auftrag import AuftragError, lies_auftrag, schnuere_auftrag

WERTE = {"vorname": "Felix", "lebenslauf_datei": "", "anschreiben_datei": ""}


def paket(tmp_path):
    lebenslauf = tmp_path / "Lebenslauf.pdf"
    anschreiben = tmp_path / "Anschreiben.pdf"
    lebenslauf.write_bytes(b"%PDF-1.4 lebenslauf")
    anschreiben.write_bytes(b"%PDF-1.4 anschreiben")
    werte = dict(WERTE)
    werte["lebenslauf_datei"] = str(lebenslauf)
    werte["anschreiben_datei"] = str(anschreiben)
    return werte


def test_schnuert_ordner_mit_beiden_pdfs(tmp_path):
    ordner = schnuere_auftrag(
        tmp_path / "raus", "job-1", "ADAC", "AI Engineer", "https://example.org/x", paket(tmp_path)
    )
    assert (ordner / "auftrag.json").exists()
    assert (ordner / "Lebenslauf.pdf").read_bytes() == b"%PDF-1.4 lebenslauf"
    assert (ordner / "Anschreiben.pdf").read_bytes() == b"%PDF-1.4 anschreiben"


def test_pfade_im_paket_zeigen_auf_das_paket(tmp_path):
    """Im Container gibt es die Windows-Pfade nicht. Das Paket muss sich
    selbst genuegen."""
    ordner = schnuere_auftrag(
        tmp_path / "raus", "job-1", "ADAC", "AI Engineer", "https://example.org/x", paket(tmp_path)
    )
    daten = json.loads((ordner / "auftrag.json").read_text(encoding="utf-8"))
    assert daten["werte"]["lebenslauf_datei"] == "Lebenslauf.pdf"
    assert daten["werte"]["anschreiben_datei"] == "Anschreiben.pdf"


def test_fehlende_pdf_bricht_ab(tmp_path):
    werte = dict(WERTE)
    werte["lebenslauf_datei"] = str(tmp_path / "gibt-es-nicht.pdf")
    werte["anschreiben_datei"] = str(tmp_path / "auch-nicht.pdf")
    with pytest.raises(AuftragError):
        schnuere_auftrag(tmp_path / "raus", "job-1", "ADAC", "R", "https://example.org/x", werte)


def test_lies_auftrag_macht_pfade_wieder_absolut(tmp_path):
    ordner = schnuere_auftrag(
        tmp_path / "raus", "job-1", "ADAC", "AI Engineer", "https://example.org/x", paket(tmp_path)
    )
    daten = lies_auftrag(ordner)
    assert daten["werte"]["lebenslauf_datei"] == str(ordner / "Lebenslauf.pdf")
    assert daten["job_id"] == "job-1"
    assert daten["firma"] == "ADAC"


def test_lies_auftrag_ohne_datei_wirft(tmp_path):
    with pytest.raises(AuftragError):
        lies_auftrag(tmp_path)


def test_pfadtraversal_mit_relativem_ausbruch(tmp_path):
    """Relativer Ausbruch ../ wird abgewiesen."""
    ordner = schnuere_auftrag(
        tmp_path / "raus", "job-1", "ADAC", "AI Engineer", "https://example.org/x", paket(tmp_path)
    )
    # Manipuliere die auftrag.json
    daten_dict = json.loads((ordner / "auftrag.json").read_text(encoding="utf-8"))
    daten_dict["werte"]["lebenslauf_datei"] = "../../geheim.pdf"
    (ordner / "auftrag.json").write_text(json.dumps(daten_dict, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(AuftragError):
        lies_auftrag(ordner)


def test_pfadtraversal_mit_absolutem_pfad(tmp_path):
    """Absoluter Pfad wird abgewiesen."""
    ordner = schnuere_auftrag(
        tmp_path / "raus", "job-1", "ADAC", "AI Engineer", "https://example.org/x", paket(tmp_path)
    )
    # Manipuliere die auftrag.json mit einem absoluten Pfad
    daten_dict = json.loads((ordner / "auftrag.json").read_text(encoding="utf-8"))
    # Erstelle eine Datei ausserhalb des Pakets
    geheim = tmp_path / "geheim.pdf"
    geheim.write_bytes(b"%PDF-1.4 geheim")
    daten_dict["werte"]["lebenslauf_datei"] = str(geheim)
    (ordner / "auftrag.json").write_text(json.dumps(daten_dict, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(AuftragError):
        lies_auftrag(ordner)
