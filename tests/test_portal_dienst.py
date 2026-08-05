import json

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
    # Alle fuenf Nicht-Sende-Status aus lauf._STATUS - ungewiss war hier bis
    # zur Fix-Runde nicht mitgeprueft, obwohl gerade er in Task 7 neu
    # eingefuehrt wurde (Absenden-Klick warf nach dem Finden des Knopfs).
    for status in ("offen", "wartet_auf_freigabe", "verworfen", "angehalten", "ungewiss"):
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


# -- Fix-Runde 1 (Review-Befund Important 3) ---------------------------------
#
# Ein abgeschickter Lauf ohne lauf_id oder mit unbekannter job_id wurde bisher
# per continue stillschweigend verworfen - cmd_portal_import zaehlte nur die
# geschriebenen Eintraege, der Verlust war nirgends sichtbar. Genau das
# unterlaeuft die 90-Tage-Sperre: die Bewerbung ging raus, taucht aber nie in
# der Historie auf. uebernimm_laeufe bekommt dafuer einen optionalen
# Sammel-Parameter, der Rueckwaertskompatibilitaet wahrt (bestehende Aufrufe
# mit drei Argumenten sind unveraendert).


def test_lauf_ohne_lauf_id_wird_als_uebersprungen_gemeldet(tmp_path):
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    lauf = {**neuer_lauf("job-1"), "status": "abgeschickt", "lauf_id": ""}
    with laeufe.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(lauf, ensure_ascii=False) + "\n")

    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS, uebersprungen)

    assert geschrieben == []
    assert len(uebersprungen) == 1
    assert "lauf_id" in uebersprungen[0]["grund"]


def test_unbekannte_job_id_wird_als_uebersprungen_gemeldet(tmp_path):
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("gibt-es-nicht"), "status": "abgeschickt"})

    uebersprungen: list[dict] = []
    assert uebernimm_laeufe(laeufe, historie, JOBS, uebersprungen) == []
    assert len(uebersprungen) == 1
    assert uebersprungen[0]["job_id"] == "gibt-es-nicht"


def test_bereits_uebernommener_lauf_zaehlt_nicht_als_verlust(tmp_path):
    """Idempotenz ist kein Verlust: ein Lauf, der schon in der Historie
    steht, gehoert nicht in die Verlust-Meldung - sonst waere jeder
    wiederholte Import-Lauf voller falscher Alarme."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt"})

    uebernimm_laeufe(laeufe, historie, JOBS)
    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS, uebersprungen)

    assert geschrieben == []
    assert uebersprungen == []


# -- Schlusspruefung: ApplicationError/AttributeError entkam roh, Schleife --
# -- brach mitten drin ab ----------------------------------------------------
#
# Befund: append_application wurde bisher ausserhalb jedes try/except
# aufgerufen. Ein einzelner kaputter Lauf (ungueltiges "beendet"-Datum oder
# eine nicht-stringwertige lauf_id) liess die Ausnahme ungefangen aus
# uebernimm_laeufe und damit aus cmd_portal_import entkommen - als
# Traceback, nicht als Meldung wie bei den anderen Verlustarten. Schwerer:
# der Abbruch passierte mitten in der Schleife ueber read_laeufe(), sodass
# nachfolgende gueltige Laeufe weder geschrieben noch als uebersprungen
# gemeldet wurden.


def test_lauf_mit_ungueltigem_versendet_am_wird_als_uebersprungen_gemeldet(tmp_path):
    """Repro aus der Schlusspruefung: 'beendet': 'gestern' laesst
    store._pruefe_datum einen ApplicationError werfen ('versendet_am muss
    ein Datum im Format JJJJ-MM-TT sein'). Der darf nicht aus
    uebernimm_laeufe entkommen."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt", "beendet": "gestern"})

    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS, uebersprungen)

    assert geschrieben == []
    assert len(uebersprungen) == 1
    assert "gestern" in uebersprungen[0]["grund"] or "versendet_am" in uebersprungen[0]["grund"]
    assert read_applications(historie) == []


def test_lauf_mit_nicht_string_lauf_id_wird_als_uebersprungen_gemeldet(tmp_path):
    """Repro aus der Schlusspruefung: eine von Hand geschriebene Zeile mit
    lauf_id als Zahl liess bisher ein rohes AttributeError aus
    store.append_application entkommen (jetzt: ApplicationError, siehe
    tests/test_applications.py::test_a_non_string_lauf_id_is_refused)."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    lauf = {**neuer_lauf("job-1"), "status": "abgeschickt", "lauf_id": 12345}
    with laeufe.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(lauf, ensure_ascii=False) + "\n")

    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS, uebersprungen)

    assert geschrieben == []
    assert len(uebersprungen) == 1
    assert "lauf_id" in uebersprungen[0]["grund"]
    assert read_applications(historie) == []


def test_kaputter_lauf_zwischen_zwei_gueltigen_stoppt_die_schleife_nicht(tmp_path):
    """Die Kernregression: ein kaputter Lauf sitzt zwischen zwei gueltigen -
    beide gueltigen muessen trotzdem in die Historie geschrieben werden.
    Vor dem Fix waere die Ausnahme beim zweiten (kaputten) Lauf ungefangen
    aus der Schleife entkommen und haette den dritten (gueltigen) Lauf nie
    erreicht."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    jobs = {
        "job-1": {"firma": "ADAC", "rolle": "AI Engineer"},
        "job-2": {"firma": "BASF", "rolle": "ML Engineer"},
    }
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt"})
    append_lauf(laeufe, {**neuer_lauf("job-1"), "status": "abgeschickt", "beendet": "gestern"})
    append_lauf(laeufe, {**neuer_lauf("job-2"), "status": "abgeschickt"})

    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe, historie, jobs, uebersprungen)

    assert len(geschrieben) == 2
    assert len(uebersprungen) == 1
    eintraege = read_applications(historie)
    assert len(eintraege) == 2
    assert {e["firma"] for e in eintraege} == {"ADAC", "BASF"}


def test_grossschreibung_und_leerzeichen_im_status_werden_normalisiert(tmp_path):
    """laeufe.jsonl wird auch von Hand gepflegt (dieselbe Eigenschaft wie bei
    applications.jsonl) - read_laeufe liest eine solche Zeile ungeprueft
    zurueck. Gross-/Kleinschreibung und umlaufende Leerzeichen duerfen eine
    tatsaechlich abgeschickte Bewerbung nicht stillschweigend aus der
    Historie fernhalten, dieselbe Normalisierung wie in browser.sende_ab."""
    laeufe = tmp_path / "laeufe.jsonl"
    historie = tmp_path / "applications.jsonl"
    lauf = {**neuer_lauf("job-1"), "status": "Abgeschickt "}
    with laeufe.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(lauf, ensure_ascii=False) + "\n")

    geschrieben = uebernimm_laeufe(laeufe, historie, JOBS)

    assert len(geschrieben) == 1
