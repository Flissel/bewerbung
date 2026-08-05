from bewerbung.portal.dienst import uebernimm_laeufe
from bewerbung.portal.lauf import append_lauf, neuer_lauf
from bewerbung.store import read_applications

JOBS = {"job-1": {"firma": "ADAC", "rolle": "AI Engineer"}}


def test_abgeschickte_laeufe_landen_in_der_historie(tmp_path):
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt"})

    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS)
    assert len(geschrieben) == 1
    eintraege = read_applications(historie)
    assert eintraege[0]["firma"] == "ADAC"
    assert eintraege[0]["kanal"] == "portal"


def test_offene_laeufe_kommen_nicht_in_die_historie(tmp_path):
    """Nur was wirklich rausging, zaehlt als Bewerbung."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    for status in ("offen", "wartet_auf_freigabe", "verworfen", "angehalten"):
        append_lauf(laeufe, {**neuer_lauf("job-1"), "status": status})

    assert uebernimm_laeufe(laeufe, historie, JOBS) == []
    assert read_applications(historie) == []


def test_derselbe_lauf_wird_nicht_zweimal_uebernommen(tmp_path):
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt"})

    uebernimm_laeufe(laeufe, historie, JOBS)
    uebernimm_laeufe(laeufe, historie, JOBS)
    assert len(read_applications(historie)) == 1


def test_unbekannte_job_id_wird_uebersprungen(tmp_path):
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("gibt-es-nicht"), "status": "abgeschickt"})

    assert uebernimm_laeufe(laeufe, historie, JOBS) == []
