import pytest

from bewerbung.portal.lauf import (
    LaufError,
    append_lauf,
    neuer_lauf,
    pruefe_token,
    read_laeufe,
)


def test_neuer_lauf_hat_kennung_und_token():
    lauf = neuer_lauf("job-1")
    assert lauf["job_id"] == "job-1"
    assert lauf["status"] == "offen"
    assert len(lauf["token"]) >= 16
    assert lauf["lauf_id"]


def test_zwei_laeufe_haben_verschiedene_token():
    assert neuer_lauf("job-1")["token"] != neuer_lauf("job-1")["token"]


def test_schreiben_und_lesen(tmp_path):
    pfad = tmp_path / "laeufe.jsonl"
    lauf = neuer_lauf("job-1")
    append_lauf(pfad, {**lauf, "status": "abgeschickt"})
    gelesen = read_laeufe(pfad)
    assert len(gelesen) == 1
    assert gelesen[0]["status"] == "abgeschickt"


def test_kaputte_zeile_wird_uebersprungen(tmp_path):
    pfad = tmp_path / "laeufe.jsonl"
    append_lauf(pfad, neuer_lauf("job-1"))
    with pfad.open("a", encoding="utf-8") as handle:
        handle.write("{kein json\n")
    append_lauf(pfad, neuer_lauf("job-2"))
    assert [e["job_id"] for e in read_laeufe(pfad)] == ["job-1", "job-2"]


def test_nel_zeichen_zerlegt_die_datei_nicht(tmp_path):
    """U+0085 kommt nachweislich in echten Stellendaten vor. str.splitlines()
    trennt daran - Datei-Iteration nicht."""
    pfad = tmp_path / "laeufe.jsonl"
    append_lauf(pfad, {**neuer_lauf("job-1"), "notiz": "ZeileZeile"})
    assert len(read_laeufe(pfad)) == 1


def test_unbekannter_status_wird_abgelehnt(tmp_path):
    with pytest.raises(LaufError):
        append_lauf(tmp_path / "laeufe.jsonl", {**neuer_lauf("job-1"), "status": "irgendwas"})


def test_token_pruefung_laesst_richtiges_paar_durch():
    lauf = neuer_lauf("job-1")
    pruefe_token(lauf, lauf["lauf_id"], lauf["token"])


def test_falscher_token_wirft():
    lauf = neuer_lauf("job-1")
    with pytest.raises(LaufError):
        pruefe_token(lauf, lauf["lauf_id"], "falsch")


def test_token_eines_anderen_laufs_wirft():
    a, b = neuer_lauf("job-1"), neuer_lauf("job-2")
    with pytest.raises(LaufError):
        pruefe_token(a, a["lauf_id"], b["token"])


def test_falsche_lauf_id_wirft():
    lauf = neuer_lauf("job-1")
    with pytest.raises(LaufError):
        pruefe_token(lauf, "anderer-lauf", lauf["token"])


def test_leerer_token_wird_abgelehnt_selbst_wenn_beide_seiten_leer_sind():
    """Die letzte Schranke darf sich nicht auf die Schreibvalidierung
    stromaufwaerts (append_lauf) verlassen: read_laeufe liest eine Zeile mit
    leeren Pflichtfeldern ungeprueft zurueck, und "" == "" sowie
    secrets.compare_digest("", "") sind beide wahr."""
    lauf = {**neuer_lauf("job-1"), "lauf_id": "", "token": ""}
    with pytest.raises(LaufError):
        pruefe_token(lauf, "", "")


def test_leerer_token_bei_gueltiger_lauf_id_wird_abgelehnt():
    lauf = neuer_lauf("job-1")
    lauf["token"] = ""
    with pytest.raises(LaufError):
        pruefe_token(lauf, lauf["lauf_id"], "")


def test_leere_lauf_id_bei_gueltigem_token_wird_abgelehnt():
    lauf = neuer_lauf("job-1")
    with pytest.raises(LaufError):
        pruefe_token(lauf, "", lauf["token"])


def test_status_ungewiss_ist_gueltig(tmp_path):
    """Fix-Runde 2: "ungewiss" stand fuer einen Absenden-Klick, der warf und
    unklar liess, ob er durchging (der Absende-Weg ist entfernt, R49 M7; alte
    Zeilen bleiben). append_lauf muss diesen Status wie jeden anderen gueltigen
    akzeptieren."""
    pfad = tmp_path / "laeufe.jsonl"
    append_lauf(pfad, {**neuer_lauf("job-1"), "status": "ungewiss"})
    gelesen = read_laeufe(pfad)
    assert len(gelesen) == 1
    assert gelesen[0]["status"] == "ungewiss"
