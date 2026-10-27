# H4: Versand per E-Mail nach der Freigabe im Pult — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Gibt Felix eine Bewerbung im Pult frei, geht sie ohne weiteren Schritt raus: mit E-Mail-Weg sofort als Mail an die Bewerbungsadresse, mit Portal-Weg als „Handarbeit nötig“ (bis H5).

**Architecture:**
- **Versandziel:** Je Bewerbung gilt das jüngste Ereignis `versand.ziel_gesetzt` (`kanal`, `an`). Gesetzt wird es aus der Anzeige bei der Aufnahme, per CLI oder auf der Pult-Karte. Keine Schema-Migration.
- **Bindung:** Der Zustandsautomat bleibt, wie er ist. Für den E-Mail-Weg baut ein neuer `portal_binding_provider` eine Mail-Bindung. Deren `field_fingerprint` deckt Empfänger, Betreff, Mailtext-Vorlage, Anschreiben-PDF und Lebenslauf-Vorlage ab. Freigegeben ist also genau das, was rausgeht.
- **Eine Freigabe genügt:** Wurde die Unterlagen-Freigabe im Pult erteilt, mit bestätigtem Empfänger, verbraucht die Zentrale im selben Tick die Versand-Freigabe derselben Fassung selbst. Die Freigabe-Mail „Versand“ an Felix entfällt dann. Der Mail-Link-Weg bleibt zweistufig.
- **Versanddienst:** Ein eigener Container `versand` ist der einzige Ort mit dem Gmail-Versandpasswort. Der Tick ruft ihn über das interne Netz `bewerbung-versand` und bekommt einen Beleg zurück; zu Gmail kommt nur `versand`, über ein zweites Netz `bewerbung-versand-aus`. Jede Abgabe geht höchstens einmal raus, gesichert über `effect_key`.
- **Schalter:** `BEWERBUNG_VERSAND=aus|email`, Vorgabe `aus` (heutiges Verhalten). Vor dem Einschalten schickt `bewerbung versand-probe` die echte Mail an Felix selbst.

**Tech Stack:** Python 3.11, FastAPI (Extra `ui`), SQLite, `smtplib`/`urllib` (Standardbibliothek), pytest (`uv run --extra ui pytest`). sales-claw: Starlette, Tests im Container.

**Spec:** `docs/superpowers/specs/2026-10-20-hermes-pruefer-design.md` (§2 „Abgabe nach Freigabe automatisch“, §4 Punkt 7, §5.5, §9 Punkt 4). Fahrplan H4: `docs/superpowers/plans/2026-10-20-hermes-pruefer-fahrplan.md`. Vorgeschichte: `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` §5.4, §10, §16.

**Felix' Entscheidungen (27.10.2026):** Bei Freigabe im Pult wird der Versandweg automatisch bedient. Die Pult-Freigabe deckt Unterlagen **und** Versand. CAPTCHAs werden nie agentisch gelöst, sondern an Felix übergeben (betrifft H5).

**Zwei Repos:**
- **bewerbung** (`C:\Users\User\Documents\Code\bewerbung`), Branch `feat/h4-versand` von `master`: Tasks 1–5.
- **sales-claw**, eigener Worktree von `origin/feat/stufe-1-fundament`, Branch `feat/bewerbungen-versand`: Task 6.

## Global Constraints

**Sicherheit und Geheimnisse**
- Das Versandpasswort (`VERSAND_SMTP_PASSWORT`, eigenes Gmail-App-Passwort) steht nur in der Umgebung des Containers `versand`, nie in Tick, UI, Repo, Logs oder Antworten. Felix trägt es selbst ein.
- Tick und Versanddienst sprechen über ein eigenes internes Netz `bewerbung-versand`. Für SMTP zu `smtp.gmail.com` hängt nur `versand` zusätzlich am Netz `bewerbung-versand-aus` (nicht intern); ein Dienst allein auf einem internen Netz käme nie zu Gmail. Kopf `X-Versand-Key`, verglichen mit `hmac.compare_digest`. Ist der Schlüssel leer, antwortet der Dienst immer 503.
- Je Mail genau ein Empfänger, kein Cc/Bcc. Erlaubt ist nur `^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$` mit ASCII-Domain, gespeichert in Kleinschreibung.
- Probe-Mails (`probe: true`) gehen immer an `VERSAND_PROBE_AN`, egal was in `an` steht.

**Ablauf und Daten**
- **Schalter:** `BEWERBUNG_VERSAND` ist `aus` (Vorgabe, `GesperrterVersand` wie heute) oder `email`. Ein anderer Wert lässt `zentrale-tick` mit Exit 2 enden.
- **Höchstens einmal:** Eine Abgabe geht höchstens einmal raus. Der Dienst merkt sich jeden `effect_key` vor dem SMTP-Versuch. Ein zweiter Aufruf mit demselben Schlüssel versendet nie, er liefert den alten Beleg oder `unklar`. `versand_unklar` wird nie wiederholt.
- **Neue Ereignistypen:** `versand.ziel_gesetzt` `{kanal, an, quelle}` und `versand.ziel_bestaetigt` `{fassung, kanal, an}`.
- **Fingerabdruck der Mail-Bindung:** `"sha256:" + sha256(kanonisches JSON)` über `{kanal, an, betreff, mailtext_vorlage_sha256, anschreiben_sha256, lebenslauf_vorlage_sha256, processing_binding, text_sha256, anhang_namen}`. `text_sha256` ist `"sha256:<hex>"` des fertigen Mailtexts nach `format_map`, `anhang_namen` die Liste der beiden Dateinamen in Reihenfolge — so deckt der Fingerabdruck die ganze Mail, die Felix freigibt. Kanonisches JSON heißt `json.dumps(…, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
- **Pseudo-Adresse der Mail-Bindung:** `https://mail.versand.invalid/<application_id>`, Host `mail.versand.invalid`, `screenshot_version=0`.
- **Belege:** `receipt_ref` passt auf `^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$`. Das ist `"mail-" + sha256(Message-ID)[:32]` und `"vorbereitet-" + fingerabdruck[7:39]`.
- **Pult-Fehler:** Vertrag wie in H1 (`{"detail": "<code>"}`), neu ist 409 `versandziel_geaendert`.
- **Mail-Format:**
  - Absender: `VERSAND_SMTP_USER`, Anzeigename aus `profil` (`kontakt.name`).
  - Betreff: `Brief.betreff`.
  - Text: aus der Vorlage `BEWERBUNG_VERSAND_VORLAGE` mit `{anrede}`, `{rolle}`, `{firma}`, `{gruss}`, `{name}`.
  - Anhänge: `<Vorname>_<Nachname>_Anschreiben.pdf` und `<Vorname>_<Nachname>_Lebenslauf.pdf`.
- **Nichts erfinden:** Der Mailtext enthält nur die Vorlage und Felder aus Brief und Profil.

**Repo-Regeln**
- Keine neuen Abhängigkeiten, keine Schema-Migration, kein neuer `ApplicationStatus`.
- Commits enden mit Leerzeile und `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nie `git add -A`. `scripts/lebenslauf_korrektur_2026_09_30.py` nie stagen, `profil/` nicht anfassen.
- Tests der Zentrale: `uv run --extra ui pytest <dateien> -q` im Vordergrund. Die ganze Suite (rund 40 min) läuft nur in Task 5.

**Nicht in diesem Plan:**
- Portal-Weg (H5): bis dahin „Handarbeit nötig“.
- Tagesgrenze für Mails: Jede Mail braucht Felix' Freigabe.
- Tracker-Eintrag in career-ops (kommt mit H6).
- Ein Versandziel aus Hermes' Vollständigkeitsprüfung (H2).

## Review Focus

1. **Empfänger zwischen Ansehen und Freigeben geändert:** Felix sieht `a@x.de` und gibt frei, inzwischen steht `b@y.de` im Versandziel. Erwartet: keine automatische Versand-Freigabe, die Versand-Freigabe-Mail geht wie früher an Felix. Test in Task 5.
2. **Zeitüberschreitung nach angenommener Mail:** Der Dienst antwortet nicht, obwohl Gmail die Mail angenommen hat. Erwartet: `versand_unklar`, kein zweiter Versand, Karte und Verlauf sagen „Versand unklar – in Gmail ‚Gesendet' prüfen“. Tests in Task 3 und Task 5.
3. **Präparierte Anzeige mit fremder Adresse oder mehreren Adressen:** Erwartet: Die Adresse wird nur vorgeschlagen und auf der Karte gezeigt. Bei Freemail-Domains kommt eine Warnung. Versandt wird nur an genau die Adresse, die Felix mit der Freigabe bestätigt hat. Tests in Task 1 und Task 4.
4. **Absturz zwischen Reservieren und Senden, oder zweimal derselbe `effect_key`:** Erwartet: höchstens eine Mail. Tests in Task 3.
5. **Probe-Mail landet beim Arbeitgeber:** `versand-probe` mit gesetztem Versandziel. Erwartet: Die Mail geht nur an `VERSAND_PROBE_AN`, der Betreff beginnt mit `[Probe → <an>]`, und kein Zustand ändert sich. Test in Task 3.

---

### Task 1: Versandziel je Bewerbung (bewerbung)

**Files:**
- Create: `src/bewerbung/zentrale/versandziel.py`
- Modify:
  - `src/bewerbung/zentrale/aufnahme.py`: nach `create_application` das Versandziel setzen;
  - `src/bewerbung/cli.py`: Unterbefehl `versandziel`.
- Test: `tests/test_zentrale_versandziel.py` (neu)

**Interfaces:**
- Consumes: `package.finde_bewerbungsadresse(text, eigene_adresse)`, `repository._insert_event` bzw. `append_event`, `jobs.description`.
- Produces:
  - `@dataclass(frozen=True) class Versandziel`: `kanal: Literal["email","portal"]`, `an: str | None`, `quelle: str`, `gesetzt_am: str | None`.
  - `versandziel_lesen(repository, application_id) -> Versandziel`: das jüngste `versand.ziel_gesetzt`. Gibt es keins, gilt `kanal = applications.channel`, `an = None`, `quelle = "aufnahme"`. Unbekannte Bewerbung: `KeyError`.
  - `versandziel_setzen(repository, application_id, *, kanal, an, quelle, von) -> Versandziel`:
    - `kanal="email"` verlangt eine gültige Adresse (Regex aus den Global Constraints), sonst `ValueError`;
    - `kanal="portal"` verlangt `an=None`;
    - Adresse wird in Kleinschreibung gespeichert;
    - Akteur `von`, Ereignis `versand.ziel_gesetzt`.
  - `adresse_pruefen(an: str) -> str`: normalisiert die Adresse oder wirft `ValueError`.
  - `freemail_warnung(an: str | None) -> str | None`: `"Freemail-Adresse – passt sie zur Firma?"` für die Domains `gmail.com, googlemail.com, gmx.de, gmx.net, web.de, t-online.de, outlook.com, hotmail.com, yahoo.com, icloud.com`, sonst `None`.
  - `vorschlag_aus_anzeige(repository, application_id, eigene_adresse) -> str | None`: `finde_bewerbungsadresse` auf `jobs.description`.
  - CLI `bewerbung versandziel APP (--email ADRESSE | --portal | --vorschlag) [--database]`:
    - `--vorschlag` setzt die Adresse aus der Anzeige mit `quelle="anzeige"`, oder meldet „keine Adresse in der Anzeige“ (Exit 1);
    - ohne Option gibt der Befehl das aktuelle Ziel aus;
    - `--alle-offenen` wendet `--vorschlag` auf alle Bewerbungen in `wartet_auf_unterlagenfreigabe` ohne gesetztes Ziel an.
  - Aufnahme: `kanal="email"` und Adresse gefunden → Ziel setzen mit `quelle="anzeige"`, `von="aufnahme"`. `kanal="email"` ohne Adresse → Ziel `portal` mit `quelle="keine_adresse"`, damit ein E-Mail-Kanal nie ohne Empfänger bleibt.

- [ ] **Step 1: Failing tests**

```python
def test_ohne_ereignis_gilt_der_aufnahme_kanal(tmp_path):
    assert versandziel_lesen(repo, app) == Versandziel("portal", None, "aufnahme", None)

def test_setzen_und_lesen_nimmt_das_juengste(tmp_path):
    versandziel_setzen(repo, app, kanal="email", an="Jobs@Firma.DE", quelle="cli", von="felix")
    versandziel_setzen(repo, app, kanal="email", an="hr@firma.de", quelle="pult", von="felix")
    assert versandziel_lesen(repo, app).an == "hr@firma.de"

@pytest.mark.parametrize("an", ["", "kein-at", "a@b", "x@y.de, z@y.de", "Name <x@y.de>", "x@bü.de", "x@y.de\nBcc: z@y.de"])
def test_ungueltige_adresse_valueerror(tmp_path, an): ...

def test_portal_mit_adresse_valueerror(tmp_path): ...
def test_freemail_warnung(): assert freemail_warnung("max@gmx.de") and freemail_warnung("jobs@firma.de") is None
def test_aufnahme_email_ohne_adresse_wird_portal(tmp_path): ...       # quelle == "keine_adresse"
def test_vorschlag_nimmt_bewerbungsadresse_nicht_eigene(tmp_path): ... # Anzeige mit felix@… und bewerbung@firma.de
def test_cli_versandziel_setzen_zeigen_vorschlag(tmp_path, capsys): ...
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `uv run --extra ui pytest tests/test_zentrale_versandziel.py tests/test_zentrale_aufnahme.py tests/test_cli.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Versandziel je Bewerbung`.

---

### Task 2: Versandauftrag, Mail-Bindung und Versand-Port (bewerbung)

**Files:**
- Create: `src/bewerbung/zentrale/versand.py`
- Create: `deploy/bot/versand_mail.beispiel.txt` (Vorgabe-Mailtext)
- Test: `tests/test_zentrale_versand.py` (neu)

**Interfaces:**
- Consumes:
  - Task 1 `versandziel_lesen`;
  - `entwuerfe.entwurf_fuer_version` (Brief);
  - `zustellung._anschreiben` mit Hash-Prüfung;
  - `durchsicht.lebenslauf_rendern(vorlage)`;
  - `betrieb.gesperrte_portalbindung`;
  - `control.contracts.PortalBindingV1`, `ExecutionReceiptV1`.
- Produces:
  - `@dataclass(frozen=True) class Anhang`: `name: str`, `inhalt: bytes`, `sha256: str` (`"sha256:<hex>"`).
  - `@dataclass(frozen=True) class Versandauftrag`: `application_id`, `artifact_version`, `an`, `betreff`, `text`, `von_name`, `anhaenge: tuple[Anhang, ...]`, `fingerabdruck: str`.
  - `fingerabdruck(...) -> str`: nach der Formel aus den Global Constraints.
  - `@dataclass(frozen=True) class VersandQuellen`: `artifact_root`, `profil_pfad`, `mailtext_vorlage`, `lebenslauf_vorlage` (Pfade). Provider und Port bekommen dasselbe Objekt.
  - `versandauftrag_bauen(repository, application_id, artifact_version, quellen: VersandQuellen, *, processing_binding, mit_anhaengen: bool) -> Versandauftrag`:
    - wirft `VersandNichtMoeglich(grund)` bei `kanal != "email"` (`kein_email_weg`), ohne Adresse (`keine_adresse`), ohne lesbaren Brief (`kein_brief`), bei abweichendem PDF-Hash (`anschreiben_fehlt`) und ohne Vorlage (`vorlage_fehlt`);
    - mit `mit_anhaengen=False` rendert er nichts. Der Fingerabdruck braucht nur die Hashes der Vorlagen und des Anschreibens.
  - `versand_bindung(repository, quellen: VersandQuellen) -> Callable[[str, str, int, str], PortalBindingV1]`, die Provider-Fabrik:
    - mit E-Mail-Ziel und baubarem Auftrag eine Mail-Bindung (Pseudo-Adresse, Fingerabdruck);
    - sonst `gesperrte_portalbindung(...)`;
    - deterministisch: zweimal aufgerufen, gleiche Bindung.
  - `class MailVersand(repository, dienst, quellen: VersandQuellen)` mit `prepare(binding) -> ExecutionReceiptV1` und `send_once(binding, effect_key) -> ExecutionReceiptV1`:
    - **`prepare`:** Mail-Bindung und Auftrag baubar → `prepared` mit `receipt_ref="vorbereitet-…"`; sonst `blocked_before_effect` (Portal-Weg und alle Fehlerfälle, wird zu „Handarbeit nötig“).
    - **`send_once`:** Den Auftrag mit Anhängen bauen. Weicht sein Fingerabdruck von `binding.field_fingerprint` ab, kommt `blocked_before_effect`. Sonst `dienst.senden(auftrag, effect_key, probe=False)` aufrufen und die Antwort abbilden: `gesendet` → `sent` mit `receipt_ref`, `nicht_gesendet` → `blocked_before_effect`, `unklar` → `effect_uncertain` mit `receipt_ref="unklar-" + effect_key[:24]`. Eine Ausnahme des Clients wird weitergereicht (die Runtime macht daraus `effect_uncertain`).
    - **Abhängigkeit:** Der Dienst-Client wird injiziert. In diesem Task ist es eine Attrappe, der echte Client kommt in Task 3. Protokoll `VersandDienst.senden(auftrag, effect_key, *, probe) -> DienstAntwort` mit `ergebnis: Literal["gesendet","nicht_gesendet","unklar"]`, `beleg: str | None`, `grund: str | None`.
  - Vorgabe-Mailtext (`deploy/bot/versand_mail.beispiel.txt`), wörtlich:

```text
{anrede}

anbei sende ich Ihnen meine Bewerbung als {rolle}. Anschreiben und Lebenslauf finden Sie im Anhang.

Ich freue mich auf Ihre Rückmeldung.

{gruss}
{name}
```

- [ ] **Step 1: Failing tests**

```python
def test_mail_bindung_deterministisch_und_deckt_empfaenger(tmp_path):
    b1 = provider(app, run, 1, pb); b2 = provider(app, run, 1, pb)
    assert b1 == b2 and b1.portal_host == "mail.versand.invalid"
    versandziel_setzen(repo, app, kanal="email", an="b@firma.de", quelle="cli", von="felix")
    assert provider(app, run, 1, pb).field_fingerprint != b1.field_fingerprint

def test_portal_weg_bekommt_gesperrte_bindung_und_prepare_blockiert(tmp_path): ...
def test_prepare_ohne_adresse_blockiert(tmp_path): ...
def test_send_once_bildet_dienstantworten_ab(tmp_path, attrappe): ...      # gesendet/nicht_gesendet/unklar/Ausnahme
def test_send_once_bei_geaenderter_vorlage_blockiert_ohne_dienstaufruf(tmp_path, attrappe): ...
def test_mailtext_nur_aus_vorlage_und_brief(tmp_path): ...                 # {anrede} etc. ersetzt, sonst nichts
def test_anhang_namen_aus_profil(tmp_path): ...                             # "Felix_Baumann_Anschreiben.pdf"
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `uv run --extra ui pytest tests/test_zentrale_versand.py tests/test_zentrale_zustellung.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Versandauftrag und Mail-Bindung`.

---

### Task 3: Versanddienst, Client und `versand-probe` (bewerbung)

**Files:**
- Create: `src/bewerbung/versanddienst/__init__.py`, `src/bewerbung/versanddienst/dienst.py` (FastAPI-App), `src/bewerbung/versanddienst/speicher.py` (SQLite `versand.sqlite3`)
- Modify:
  - `src/bewerbung/zentrale/versand.py`: echter Client `DienstClient` über `urllib.request`;
  - `src/bewerbung/cli.py`: `versand-dienst` und `versand-probe`;
  - `deploy/bot/docker-compose.yml`, `deploy/bot/.env.beispiel`, `tests/test_deploy_bot.py`.
- Test: `tests/test_versanddienst.py` (neu), Erweiterung von `tests/test_zentrale_versand.py`

**Interfaces:**
- Produces:
  - `GET /healthz` ohne Schlüssel liefert `{"status": "ok"}` für den Compose-Healthcheck.
  - `POST /senden` mit Kopf `X-Versand-Key` und dem Rumpf `{effect_key, application_id, an, betreff, text, von_name, anhaenge:[{name, sha256, inhalt_b64}], probe}`. Antwort: `200 {"ergebnis": "gesendet"|"nicht_gesendet"|"unklar", "beleg": str|null, "grund": str|null}`.
    - Ein leerer Schlüssel ergibt 503, ein falscher 401 (Prüfung vor dem Rumpf). Eingabefehler ergeben 422.
  - **Ablauf in `/senden`:**
    1. Rumpf und Anhang-Hashes prüfen. Bei Abweichung `nicht_gesendet`/`anhang_hash`.
    2. Den `effect_key` atomar beanspruchen (`INSERT` in `versuche(effect_key PRIMARY KEY, zustand, beleg, angelegt)`). Ist er schon vorhanden: bei `gesendet` den alten Beleg zurückgeben, sonst `unklar`.
    3. SMTP: `SMTP_SSL("smtp.gmail.com", 465, timeout=30)`, `login(VERSAND_SMTP_USER, VERSAND_SMTP_PASSWORT)`, `send_message(..., to_addrs=[ziel])`.
    4. Das Ergebnis buchen. Ein Fehler beim Verbinden oder bei `login` ergibt `nicht_gesendet`. Jeder Fehler in oder nach `send_message` ergibt `unklar`, denn Gmail kann die Mail schon angenommen haben.
  - **Probe:** `ziel = VERSAND_PROBE_AN`, der Betreff bekommt das Präfix `[Probe → <an>] `. Der Schlüssel heißt `probe-<effect_key>` und wird ebenfalls nur einmal genutzt.
  - **Message-ID:** `make_msgid(domain="bewerbung.local")`. Als `beleg` gilt `"mail-" + sha256(Message-ID)[:32]`.
  - **Logs:** keine Adresse, kein Text, kein Passwort. Es werden nur `application_id`, `ergebnis` und `grund` geloggt.
  - **Umgebung des Dienstes:** `VERSAND_SMTP_USER`, `VERSAND_SMTP_PASSWORT`, `VERSAND_PROBE_AN`, `VERSAND_DIENST_KEY`, `VERSAND_DATEN=/daten`. Das Passwort wird nach dem Lesen aus `os.environ` entfernt.
  - **`DienstClient(url, schluessel, zeitlimit=60)`:** `.senden(auftrag, effect_key, *, probe) -> DienstAntwort`. Netz- und Zeitfehler werfen `VersandDienstFehler` ohne Schlüssel im Text.
  - **CLI `bewerbung versand-probe APP [--database]`:** baut den Auftrag der aktuellen Fassung mit Anhängen und ruft `senden(..., probe=True)` mit `effect_key = "probe-" + uuid4().hex`. Der Zustand der Bewerbung bleibt unverändert. Ausgabe: Ergebnis und Ziel „an die Probeadresse“.
  - **Compose:**
    - Dienst `versand`: Image `bewerbung-bot/zentrale:m5`, Befehl `bewerbung versand-dienst`, Netze `bewerbung-versand` (internal, zum Tick) und `bewerbung-versand-aus` (Ausgang zu Gmail, nur `versand`), Volume `versand-daten:/daten`, `read_only`, `cap_drop: ALL`, kein Host-Port.
    - `zentrale-tick` bekommt zusätzlich das Netz `bewerbung-versand` und die Umgebung `BEWERBUNG_VERSAND`, `VERSAND_DIENST_URL=http://versand:8790`, `VERSAND_DIENST_KEY`, `BEWERBUNG_VERSAND_VORLAGE=/vorlagen/versand_mail.txt`.
    - Image-Tag `m5` für alle drei Zentrale-Dienste.

- [ ] **Step 1: Failing tests**

```python
def test_gleicher_effect_key_versendet_nie_zweimal(dienst, smtp_attrappe):
    r1 = post(effect_key="e1"); r2 = post(effect_key="e1")
    assert r1["ergebnis"] == "gesendet" and r2 == r1 and smtp_attrappe.anzahl == 1

def test_absturz_nach_beanspruchen_gibt_unklar(dienst, smtp_attrappe): ...   # Zeile 'reserviert' ohne Ergebnis → unklar, kein SMTP
def test_probe_geht_nur_an_probeadresse(dienst, smtp_attrappe):
    post(an="hr@firma.de", probe=True)
    assert smtp_attrappe.empfaenger == ["felix@…probe"] and smtp_attrappe.betreff.startswith("[Probe → hr@firma.de] ")
def test_anmeldefehler_nicht_gesendet_abbruch_nach_senden_unklar(dienst, smtp_attrappe): ...
def test_anhang_hash_falsch_nicht_gesendet(dienst): ...
def test_schluessel_401_503_und_kein_geheimnis_im_log(dienst, caplog): ...
def test_client_zeitueberschreitung_wirft_versanddienstfehler(): ...
def test_versand_probe_aendert_keinen_zustand(tmp_path, dienst_attrappe): ...
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren, `test_deploy_bot.py` auf die neuen Dienste, Netze und Volumes anpassen.
- [ ] **Step 4:** `uv run --extra ui pytest tests/test_versanddienst.py tests/test_zentrale_versand.py tests/test_deploy_bot.py tests/test_cli.py -q` → grün.
- [ ] **Step 5:** Commit `feat(versand): Versanddienst mit Einmal-Versand und Probe`.

---

### Task 4: Pult kennt das Versandziel (bewerbung)

**Files:**
- Modify: `src/bewerbung/zentrale/pult_daten.py`, `src/bewerbung/zentrale/pult.py`, `src/bewerbung/zentrale/freigaben.py`
- Test: `tests/test_zentrale_pult_daten.py`, `tests/test_zentrale_pult_api.py`

**Interfaces:**
- Consumes: Task 1 (`versandziel_lesen`, `versandziel_setzen`, `freemail_warnung`).
- Produces:
  - `PultKarte.versand: dict` mit `{"kanal": "email"|"portal", "an": str|null, "warnung": str|null}`.
  - `PultVerlauf.ausgang: str`, berechnet aus Status und Ereignissen:
    - `versendet` → `"versendet"`;
    - `versand_unklar` → `"unklar"`;
    - `blockiert` → `"handarbeit"`;
    - `wartet_auf_absendefreigabe`:
      - mit lebendiger, unverbrauchter send/approve-Freigabe der aktuellen Fassung → `"freigabe_per_mail"` (Felix' Klick in der Versand-Freigabe-Mail fehlt);
      - sonst mit offenem Kommando → `"wird_versendet"` (der nächste Tick führt es aus);
      - sonst → `"haengt"` (keine Freigabe, die noch wirkt, etwa nach einem `send.approve`, das als `invalid_command` scheiterte: von Hand einreichen oder archivieren);
    - `absenden_laeuft` → `"wird_versendet"`;
    - `archiviert` → `"abgelehnt"`;
    - sonst `"offen"`.
  - `PultVerlauf.versand_an: str | None`.
  - `POST /api/pult/bewerbungen/{id}/versandziel` mit `{"fassung": int, "kanal": "email"|"portal", "an"?: str, "von": str}`:
    - Antwort `{"status": "gesetzt", "versand": {...}}`;
    - nur bei Status `wartet_auf_unterlagenfreigabe` und aktueller Fassung, sonst 409 `nicht_offen`/`fassung_veraltet`;
    - ungültige Adresse ergibt 422.
  - `POST …/freigeben` nimmt zusätzlich `"versand_an": str` an, mit `""` beim Portal-Weg. Das Feld ist optional, damit die heutige sales-ui weiter funktioniert. Fehlt es, wird kein `versand.ziel_bestaetigt` geschrieben, und der Versand braucht dann die Versand-Freigabe-Mail.
    - Weicht er vom aktuellen Ziel ab, kommt 409 `versandziel_geaendert` und nichts wird verbraucht.
    - Bei Gleichheit schreibt `entscheiden_ohne_token` im selben Transaktionsblock das Ereignis `versand.ziel_bestaetigt` `{fassung, kanal, an}` mit Akteur `sales-ui:<von>`.

- [ ] **Step 1: Failing tests**

```python
def test_karte_zeigt_versandziel_und_freemail_warnung(tmp_path): ...
def test_versandziel_setzen_ueber_pult(client): ...                          # danach Karte mit neuer Adresse
def test_freigeben_mit_falschem_versand_an_409_nichts_verbraucht(client): ...  # detail == "versandziel_geaendert"
def test_freigeben_schreibt_ziel_bestaetigt(client): ...
def test_freigeben_ohne_versand_an_bleibt_moeglich_ohne_bestaetigung(client): ...
def test_verlauf_ausgang_je_status(tmp_path): ...                             # versendet/unklar/handarbeit/wird_versendet
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** `uv run --extra ui pytest tests/test_zentrale_pult_daten.py tests/test_zentrale_pult_api.py tests/test_zentrale_freigaben.py -q` → grün.
- [ ] **Step 5:** Commit `feat(zentrale): Pult zeigt und bestaetigt das Versandziel`.

---

### Task 5: Eine Freigabe im Pult deckt den Versand; Schalter (bewerbung)

**Files:**
- Modify:
  - `src/bewerbung/zentrale/freigaben.py`: `versand_freigeben_ohne_token`;
  - `src/bewerbung/zentrale/betrieb.py`: Schalter, Verdrahtung, Selbst-Freigabe im Tick;
  - `src/bewerbung/zentrale/zustellung.py`: Versand-Freigaben aus dem Pult nicht zustellen.
- Test: `tests/test_zentrale_versand_ablauf.py` (neu), Anpassungen in `tests/test_zentrale_betrieb.py`

**Interfaces:**
- Consumes: Tasks 2–4.
- Produces:
  - `freigaben.versand_freigeben_ohne_token(repository, application_id, *, artifact_version, binding_sha256, actor) -> CommandRecord`:
    - wie `entscheiden_ohne_token(approve)`, aber für Stufe `send` und Status `wartet_auf_absendefreigabe`;
    - nutzt den gemeinsamen Wächter und `_verbrauchen`.
  - `betrieb.pult_versand_freigeben(repository, approvals) -> frozenset[str]`:
    - Geht die in diesem Tick ausgestellten `send`-Freigaben durch.
    - Selbst freigegeben wird, wenn drei Bedingungen gelten: Die `documents`-Freigabe derselben Fassung wurde von einem Akteur `sales-ui:*` verbraucht. Es gibt ein `versand.ziel_bestaetigt` derselben Fassung. Dessen `an` stimmt mit `versandziel_lesen` überein.
    - Dann wird `versand_freigeben_ohne_token` mit demselben Akteur aufgerufen.
    - Rückgabe: die `approval_id`s, die die Zustellung überspringt.
  - Tick: `tick_und_zustellen` ruft `pult_versand_freigeben` nach `runtime.tick` und vor `zustellen_mit_bilanz` auf und reicht den Rest weiter.
  - `Betriebsumgebung.versand: Literal["aus","email"]`. Bei `email` verdrahtet `baue_runtime` `MailVersand` mit `DienstClient` und `versand_bindung`, bei `aus` bleibt `GesperrterVersand` wie heute.

- [ ] **Step 1: Failing tests** (echte Runtime, Dienst-Attrappe)

```python
def test_pult_freigabe_versendet_nach_zwei_ticks_genau_einmal(tmp_path, dienst_attrappe):
    freigeben_im_pult(app, fassung=1, versand_an="hr@firma.de")
    tick(); tick()
    assert status(app) == "versendet" and dienst_attrappe.aufrufe == 1
    assert keine_versandfreigabe_mail_an_felix()

def test_geaendertes_ziel_nach_freigabe_faellt_auf_freigabe_mail_zurueck(tmp_path, dienst_attrappe): ...  # Review Focus 1
def test_mail_link_freigabe_bleibt_zweistufig(tmp_path, dienst_attrappe): ...
def test_portal_weg_endet_handarbeit(tmp_path): ...                           # blockiert, Dienst nie gerufen
def test_dienst_zeitueberschreitung_endet_versand_unklar_ohne_wiederholung(tmp_path): ...  # Review Focus 2
def test_schalter_aus_verhaelt_sich_wie_heute(tmp_path): ...
def test_unbekannter_schalterwert_exit_2(tmp_path): ...
```

- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** Die berührten Testdateien laufen grün, danach die ganze Suite `uv run --extra ui pytest -q`, notfalls in drei Abschnitten.
- [ ] **Step 5:** Commit `feat(zentrale): Pult-Freigabe deckt den Versand`.

---

### Task 6: Karte und Verlauf in der sales-ui (sales-claw)

**Files:**
- Modify: `sales-mcp/ui_freigabe_bewerbung.py`
- Test: `sales-mcp/tests/test_freigabe_bewerbung.py`

**Interfaces:**
- Consumes: der Vertrag aus Task 4 (`versand`, `ausgang`, `versand_an`, Route `versandziel`, Feld `versand_an` beim Freigeben).
- Produces:
  - **Kartenzeile** (alles mit `ui._e`):
    - E-Mail-Weg: „Versand: E-Mail an <an>“, dazu die Warnung, falls vorhanden.
    - Portal-Weg: „Versand: Portal – nach Freigabe Handarbeit nötig“.
  - **Formular „Bewerbungsadresse“** (`csrf`, `fassung`, `an`): setzt den E-Mail-Weg über `POST /freigaben/bewerbung/{bid}/versandziel` und antwortet mit 303.
  - **Freigeben** trägt das angezeigte `versand_an` als verstecktes Feld mit. Der Knopf heißt beim E-Mail-Weg „Freigeben und senden“. Auf 409 `versandziel_geaendert` folgt der Hinweis „Bewerbungsadresse hat sich geändert – Seite neu laden“.
  - **Verlauf:**
    - `versendet`: „Versendet an <an>“.
    - `unklar`: „Versand unklar – in Gmail ‚Gesendet' prüfen“.
    - `handarbeit`: „Freigegeben – bitte von Hand einreichen“, mit Links wie heute.
    - `wird_versendet`: „Wird versendet …“.

- [ ] **Step 1: Failing tests:**
  - Kartenzeile je Weg, maskiert;
  - Adressformular reicht `{fassung, kanal: "email", an, von}` weiter;
  - Freigeben sendet `versand_an`;
  - 409 `versandziel_geaendert` ergibt den Hinweis;
  - Verlauf-Texte je `ausgang`.
- [ ] **Step 2:** rot.
- [ ] **Step 3:** Implementieren.
- [ ] **Step 4:** Lokale Wegwerf-DB (wie H1): `tests/test_freigabe_bewerbung.py tests/test_freigabe_newsletter.py tests/test_ui.py` → keine neuen Fehler gegenüber der Basis.
- [ ] **Step 5:** Commit `feat(ui): Bewerbungen zeigen und bestaetigen den Versandweg`.

---

### Task 7: Inbetriebnahme (erst nach Felix' OK, kein neuer Code)

Voraussetzung: Claim in `00_Meta/002_Koordination_Live.md` im secondbrain-Vault. Kein `--remove-orphans`, kein `prune`, kein `serve reset`.

- [ ] **Step 1: Zugang.** Felix legt im Google-Konto ein eigenes App-Passwort „Bewerbung Versand“ an und trägt es selbst in `~/bewerbung-bot/bot.env` ein, als `VERSAND_SMTP_PASSWORT`, mit `VERSAND_SMTP_USER` = seine Gmail-Adresse und `VERSAND_PROBE_AN` = seine Adresse. Den Dienst-Schlüssel `VERSAND_DIENST_KEY` erzeugt ein Befehl auf der VM, ohne ihn anzuzeigen (wie beim Pult-Schlüssel).
- [ ] **Step 2: Ausrollen mit Schalter `aus` (nur bewerbung).**
  - Sichern: `sichere_db.sh` und `bot.env.vor-m5-*`.
  - Stand nach `~/bewerbung-bot/repo` übertragen, `versand_mail.txt` aus der Vorgabe nach `~/bewerbung-bot/vorlagen/` kopieren, Image `m5` bauen.
  - `up -d zentrale-ui zentrale-tick versand` — `zentrale-tick` nur im Leerlauf ersetzen: keine Bewerbung in `absenden_laeuft` (`bewerbung-status`).
  - Prüfen: `/healthz` ok, `versand` healthy, vom Tick aus `POST /senden` ohne Schlüssel ergibt 401.
  - sales-claw Task 6 noch **nicht** ausrollen: erst nach Step 4 (Step 5).
- [ ] **Step 3: Probe.** `bewerbung versand-probe <eine echte Bewerbung mit E-Mail-Ziel>`. Felix prüft die Mail in seinem Postfach: Betreff, Text, beide PDFs, Absendername. Erst nach seinem OK kommt der nächste Schritt.
- [ ] **Step 4: Einschalten.** `BEWERBUNG_VERSAND=email` in `bot.env`, `zentrale-tick` neu starten — nur im Leerlauf: keine Bewerbung in `absenden_laeuft` (`bewerbung-status`); ein Neustart mitten im Versand kann ihn `versand_unklar` machen.
- [ ] **Step 5: sales-claw ausrollen.** Erst jetzt, mit Schalter `email`: Task 6 mergen (wie in H1: auf dem PC mergen und testen), dann `update.sh`. Grund für die Reihenfolge: Die neue Karte bietet beim E-Mail-Weg „Freigeben und senden“ an; mit Schalter `aus` sendet der Tick nicht, so eine Freigabe endete in `blockiert`. Die erste echte Freigabe beobachten: Ausgang `versendet` im Verlauf, die Mail liegt in Gmail unter „Gesendet“, `bewerbung-status` zeigt `send.approve` mit Akteur `sales-ui:felix`.
- [ ] **Step 6:** Fahrplan-Zeile H4 abhaken, Claim schließen.

**Rückweg:** `BEWERBUNG_VERSAND=aus` in `bot.env`, `zentrale-tick` neu starten (nur im Leerlauf wie in Step 4). Bewerbungen in `wartet_auf_absendefreigabe` bleiben dann stehen: Ihre Mail-Bindung passt nicht mehr zum Schalter `aus`, `send.approve` scheitert als `invalid_command` (Pult-Verlauf: `haengt`; auch ein Klick in einer noch offenen Versand-Freigabe-Mail endet so). Diese Bewerbungen mit `bewerbung-archivieren APP --grund "…"` beenden und bei Bedarf von Hand einreichen.
