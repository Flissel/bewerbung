from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 14

_LIVE_APPROVAL_INDEX = "approvals_one_live_per_binding_decision"
_LIVE_APPROVAL_INDEX_SQL = """
CREATE UNIQUE INDEX approvals_one_live_per_binding_decision
ON approvals (
    application_id, run_id, stage, artifact_version, binding_sha256,
    approved_decision
)
WHERE consumed_at IS NULL AND revoked_at IS NULL
"""
_LIVE_APPROVAL_INDEX_NORMALIZED_SQL = "".join(_LIVE_APPROVAL_INDEX_SQL.split()).upper()

_MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    remote INTEGER NOT NULL CHECK (remote IN (0, 1)),
    url TEXT NOT NULL,
    description TEXT NOT NULL,
    posted_at TEXT,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS rankings (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    fit INTEGER NOT NULL CHECK (fit BETWEEN 0 AND 100),
    reason TEXT NOT NULL,
    evaluated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    application_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'portal')),
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    kind TEXT NOT NULL,
    version INTEGER NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (application_id, kind, version)
);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    claim TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    source_version TEXT NOT NULL,
    covered INTEGER NOT NULL CHECK (covered IN (0, 1))
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('documents', 'send')),
    artifact_version INTEGER NOT NULL,
    binding_sha256 TEXT NOT NULL,
    token_sha256 TEXT NOT NULL,
    decision TEXT,
    created_at TEXT NOT NULL,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    command_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS follow_ups (
    application_id TEXT PRIMARY KEY REFERENCES applications(application_id),
    due_on TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""

_MIGRATION_2_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS approvals_require_approved_decision
BEFORE INSERT ON approvals
WHEN NEW.approved_decision IS NULL
BEGIN
    SELECT RAISE(ABORT, 'approved decision is required');
END;
"""

_MIGRATION_3_INDEX = """
CREATE INDEX IF NOT EXISTS evidence_artifact_scope
ON evidence(application_id, artifact_kind, artifact_version);
"""

_MIGRATION_4_CHECKPOINTS = """
CREATE TABLE workflow_checkpoints (
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    checkpoint TEXT NOT NULL,
    artifact_version INTEGER NOT NULL CHECK (artifact_version >= 0),
    payload_sha256 TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (application_id, run_id)
);
"""

_MIGRATION_4_EFFECTS = """
CREATE TABLE effects (
    effect_key TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    effect_type TEXT NOT NULL,
    binding_sha256 TEXT NOT NULL,
    state TEXT NOT NULL,
    receipt_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# Antworten der Pruefenden aus dem IMAP-Eingang (M4 Teil 1, Task 6): nur Daten.
# Eigene Tabelle statt events: events.application_id ist NOT NULL mit
# Fremdschluessel, eine Antwort ohne Kennung hat aber keine Bewerbung.
# ausgewertet_am setzt erst der spaetere Agent (oder der Betreiber).
_MIGRATION_6_EINGANG = """
CREATE TABLE durchsicht_eingang (
    eingang_id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    empfangen_am TEXT NOT NULL,
    absender TEXT NOT NULL,
    betreff TEXT NOT NULL,
    text TEXT NOT NULL CHECK (length(text) <= 50000),
    authentifiziert INTEGER NOT NULL CHECK (authentifiziert IN (0, 1)),
    application_id TEXT NULL REFERENCES applications(application_id),
    artifact_version INTEGER NULL,
    zuordnung TEXT NOT NULL CHECK (zuordnung IN ('kennung', 'keine')),
    anhaenge_json TEXT NOT NULL,
    eingelesen_am TEXT NOT NULL,
    ausgewertet_am TEXT NULL
)
"""

# Hermes-Laeufe (H2, Task 1): ein Lauf, seine Bewertungen, die Schritte des
# Treibers und der Puls des Agenten. Vier Anweisungen statt eines Skripts:
# `executescript` wuerde die offene Transaktion der Migration beenden.
_MIGRATION_7_LAEUFE: tuple[tuple[str, str], ...] = (
    (
        "laeufe",
        """
CREATE TABLE laeufe (
  lauf_id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('angefordert','laeuft','fertig','abgebrochen')),
  ziel INTEGER NOT NULL CHECK (ziel BETWEEN 1 AND 5),
  angefordert_am TEXT NOT NULL,
  angefordert_von TEXT NOT NULL,
  gestartet_am TEXT,
  auswahl_fertig_am TEXT,
  auswahl_begruendung TEXT,
  beendet_am TEXT,
  ende_grund TEXT
)
""",
    ),
    (
        "lauf_bewertungen",
        """
CREATE TABLE lauf_bewertungen (
  lauf_id TEXT NOT NULL REFERENCES laeufe(lauf_id),
  job_id TEXT NOT NULL,
  firma TEXT NOT NULL,
  rolle TEXT NOT NULL,
  score REAL NOT NULL,
  ergebnis TEXT NOT NULL CHECK (ergebnis IN ('angelegt','unter_schwelle','sperrfrist','bewerbung_existiert','lauf_voll')),
  absagegrund TEXT,
  application_id TEXT REFERENCES applications(application_id),
  bewertet_am TEXT NOT NULL,
  PRIMARY KEY (lauf_id, job_id)
)
""",
    ),
    (
        "lauf_schritte",
        """
CREATE TABLE lauf_schritte (
  schritt_id INTEGER PRIMARY KEY AUTOINCREMENT,
  lauf_id TEXT NOT NULL REFERENCES laeufe(lauf_id),
  art TEXT NOT NULL CHECK (art IN ('auswahl','schreiben')),
  application_id TEXT REFERENCES applications(application_id),
  begonnen_am TEXT NOT NULL,
  beendet_am TEXT,
  ausgang TEXT CHECK (ausgang IN ('ok','fehler','kontingent','zeitlimit')),
  exit_code INTEGER,
  dauer_s REAL,
  modellaufrufe INTEGER,
  pruefrunden INTEGER NOT NULL DEFAULT 0
)
""",
    ),
    (
        "agent_puls",
        """
CREATE TABLE agent_puls (
  agent TEXT PRIMARY KEY,
  zustand TEXT NOT NULL CHECK (zustand IN ('bereit','arbeitet','pausiert')),
  grund TEXT,
  lauf_id TEXT,
  gesehen_am TEXT NOT NULL
)
""",
    ),
)

# Antworten auf versendete Bewerbungen (A1, Task 1): Sales meldet die Mail, Hermes
# ordnet sie ein. Eine Mail kann zu mehreren Bewerbungen passen (`kandidaten_json`),
# gehoert aber erst nach der Einordnung zu einer (`application_id`): darum eine eigene
# Tabelle statt `events`, dessen `application_id` NOT NULL ist. Der Text steht nur bis
# zur Einordnung hier (dann NULL). `sofort_*` merkt sich die Sofort-Nachricht an Felix:
# erst reservieren, dann senden, nie wiederholen.
_MIGRATION_8_ANTWORT_MAILS = """
CREATE TABLE antwort_mails (
  mail_id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id TEXT NOT NULL UNIQUE,
  postfach TEXT NOT NULL CHECK (postfach IN ('gmail','gmx','vibemind')),
  von TEXT NOT NULL,
  an TEXT NOT NULL,
  betreff TEXT NOT NULL,
  datum TEXT NOT NULL,
  text TEXT,
  kalender_json TEXT,
  kandidaten_json TEXT NOT NULL,
  gemeldet_am TEXT NOT NULL,
  eingeordnet_am TEXT,
  application_id TEXT REFERENCES applications(application_id),
  art TEXT CHECK (art IN ('eingangsbestaetigung','absage','einladung','testaufgabe','rueckfrage','feedback','unklar','fremd')),
  zitat TEXT,
  sofort_reserviert_am TEXT,
  sofort_gesendet_am TEXT
)
"""

# `lauf_schritte` neu aufgebaut: Der Schritt `auswerten` (Hermes liest Antworten) gehoert
# zu keinem Lauf. SQLite kann weder NOT NULL noch CHECK nachtraeglich aendern. Die Spalten
# und ihre Reihenfolge bleiben wie in Schema 7, nur `lauf_id` darf NULL sein und `art`
# kennt `auswerten`; die letzte CHECK-Zeile erlaubt beides nur zusammen.
_MIGRATION_8_LAUF_SCHRITTE = """
CREATE TABLE lauf_schritte_neu (
  schritt_id INTEGER PRIMARY KEY AUTOINCREMENT,
  lauf_id TEXT REFERENCES laeufe(lauf_id),
  art TEXT NOT NULL CHECK (art IN ('auswahl','schreiben','auswerten')),
  application_id TEXT REFERENCES applications(application_id),
  begonnen_am TEXT NOT NULL,
  beendet_am TEXT,
  ausgang TEXT CHECK (ausgang IN ('ok','fehler','kontingent','zeitlimit')),
  exit_code INTEGER,
  dauer_s REAL,
  modellaufrufe INTEGER,
  pruefrunden INTEGER NOT NULL DEFAULT 0,
  CHECK ((art = 'auswerten') = (lauf_id IS NULL))
)
"""

# Not-Aus und Tagesuebersichten (A2, Task 2). `not_aus` ist ein Protokoll: Jede Aenderung
# im Pult ist eine neue Zeile, der juengste Eintrag (hoechste `eintrag_id`) gilt, die
# alten bleiben als Spur stehen. `von` ist der Akteur samt Praefix (`sales-ui:felix`).
# `tagesuebersichten` hat je Berliner Tag (`tag`, YYYY-MM-DD) hoechstens eine Zeile:
# wann zuletzt versucht wurde, die Uebersicht zu senden, wie oft das scheiterte und wann
# sie raus ging.
_MIGRATION_9: tuple[tuple[str, str], ...] = (
    (
        "not_aus",
        """
CREATE TABLE not_aus (
  eintrag_id INTEGER PRIMARY KEY AUTOINCREMENT,
  an INTEGER NOT NULL CHECK (an IN (0, 1)),
  von TEXT NOT NULL,
  grund TEXT,
  gesetzt_am TEXT NOT NULL
)
""",
    ),
    (
        "tagesuebersichten",
        """
CREATE TABLE tagesuebersichten (
  tag TEXT PRIMARY KEY,
  letzter_versuch_am TEXT NOT NULL,
  fehlversuche INTEGER NOT NULL DEFAULT 0,
  gesendet_am TEXT
)
""",
    ),
)


# Portal-Abgabe (Teil 1): Ein Portal-Lauf je Bewerbung und Versuch. Hoechstens ein Lauf
# je Bewerbung ist aktiv (Teilindex). `feldtabelle`, `fragen` und `antworten` sind
# JSON-Text. `portal_ereignisse` ist die Spur der Zustandswechsel und enthaelt nie
# Feldwerte.
_MIGRATION_10: tuple[tuple[str, str], ...] = (
    (
        "portal_laeufe",
        """
CREATE TABLE portal_laeufe (
  lauf_id TEXT PRIMARY KEY,
  application_id TEXT NOT NULL,
  artifact_version INTEGER NOT NULL,
  formular_url TEXT NOT NULL,
  zustand TEXT NOT NULL CHECK (zustand IN (
    'wartet_auf_worker', 'frage_offen', 'bereit', 'selbst_bewerben', 'offline',
    'fenster_angefragt', 'im_fenster', 'unklar', 'abgeschickt', 'verworfen'
  )),
  hindernis TEXT,
  feldtabelle TEXT NOT NULL DEFAULT '[]',
  feldtabelle_sha256 TEXT,
  fragen TEXT NOT NULL DEFAULT '[]',
  antworten TEXT NOT NULL DEFAULT '{}',
  fehler TEXT,
  status_code INTEGER,
  rest_nach_freigabe INTEGER NOT NULL DEFAULT 0 CHECK (rest_nach_freigabe IN (0, 1)),
  am_pc INTEGER NOT NULL DEFAULT 0 CHECK (am_pc IN (0, 1)),
  bild_version INTEGER NOT NULL DEFAULT 0,
  letzte_meldung INTEGER NOT NULL DEFAULT 0,
  letzter_befehl INTEGER NOT NULL DEFAULT 0,
  freigabe_von TEXT,
  erstellt TEXT NOT NULL,
  geaendert TEXT NOT NULL
)
""",
    ),
    (
        "portal_ereignisse",
        """
CREATE TABLE portal_ereignisse (
  id INTEGER PRIMARY KEY,
  lauf_id TEXT NOT NULL,
  art TEXT NOT NULL,
  von TEXT NOT NULL,
  nach TEXT NOT NULL,
  akteur TEXT NOT NULL,
  am TEXT NOT NULL
)
""",
    ),
)
_MIGRATION_10_INDIZES: tuple[str, ...] = (
    "CREATE UNIQUE INDEX IF NOT EXISTS portal_laeufe_ein_aktiver "
    "ON portal_laeufe(application_id) "
    "WHERE zustand NOT IN ('abgeschickt', 'verworfen')",
    "CREATE INDEX IF NOT EXISTS portal_ereignisse_lauf ON portal_ereignisse(lauf_id, id)",
)


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialize_schema(connection: sqlite3.Connection) -> None:
    with connection:
        connection.executescript(_MIGRATION_1)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (1,),
        )
        approval_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(approvals)")
        }
        if "approved_decision" not in approval_columns:
            connection.execute(
                """
                ALTER TABLE approvals ADD COLUMN approved_decision TEXT
                CHECK (approved_decision IN ('approve', 'revise', 'reject'))
                """
            )
        connection.executescript(_MIGRATION_2_TRIGGER)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (2,),
        )
        evidence_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(evidence)")
        }
        if "artifact_kind" not in evidence_columns:
            connection.execute(
                """
                ALTER TABLE evidence ADD COLUMN artifact_kind TEXT NOT NULL
                DEFAULT 'legacy'
                """
            )
        if "artifact_version" not in evidence_columns:
            connection.execute(
                """
                ALTER TABLE evidence ADD COLUMN artifact_version INTEGER NOT NULL
                DEFAULT 0 CHECK (artifact_version >= 0)
                """
            )
        connection.executescript(_MIGRATION_3_INDEX)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (3,),
        )
    _initialize_v4(connection)
    _initialize_v5(connection)
    _initialize_v6(connection)
    _initialize_v7(connection)
    _initialize_v8(connection)
    _initialize_v9(connection)
    _initialize_v10(connection)
    _initialize_v11(connection)
    _initialize_v12(connection)
    _initialize_v13(connection)
    _initialize_v14(connection)


def _initialize_v4(connection: sqlite3.Connection) -> None:
    migration_4_columns = (
        ("claimed_by", "TEXT"),
        ("claimed_at", "TEXT"),
        ("lease_until", "TEXT"),
        ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
        ("result_code", "TEXT"),
        ("last_error_code", "TEXT"),
    )
    try:
        connection.execute("BEGIN IMMEDIATE")
        command_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(commands)")
        }
        for name, declaration in migration_4_columns:
            if name not in command_columns:
                connection.execute(
                    f"ALTER TABLE commands ADD COLUMN {name} {declaration}"
                )
        if not _table_exists(connection, "workflow_checkpoints"):
            connection.execute(_MIGRATION_4_CHECKPOINTS)
        if not _table_exists(connection, "effects"):
            connection.execute(_MIGRATION_4_EFFECTS)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (4,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v5(connection: sqlite3.Connection) -> None:
    """Add revocation state and one-live-approval uniqueness atomically."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        approval_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(approvals)")
        }
        if "revoked_at" not in approval_columns:
            connection.execute("ALTER TABLE approvals ADD COLUMN revoked_at TEXT")
        if "revocation_reason" not in approval_columns:
            connection.execute(
                "ALTER TABLE approvals ADD COLUMN revocation_reason TEXT"
            )
        if _has_live_approval_binding_with_null(connection):
            raise sqlite3.IntegrityError(
                "live approval binding contains NULL unique key value"
            )
        if not _has_exact_live_approval_index(connection):
            if _schema_object_exists(connection, _LIVE_APPROVAL_INDEX):
                connection.execute(f"DROP INDEX {_LIVE_APPROVAL_INDEX}")
            connection.execute(_LIVE_APPROVAL_INDEX_SQL)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (5,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v6(connection: sqlite3.Connection) -> None:
    """Eingang fuer Antworten der Pruefenden (durchsicht_eingang), atomar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        if not _table_exists(connection, "durchsicht_eingang"):
            connection.execute(_MIGRATION_6_EINGANG)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (6,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v7(connection: sqlite3.Connection) -> None:
    """Laeufe, Bewertungen, Schritte und Agent-Puls (Hermes, H2), atomar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        for name, anweisung in _MIGRATION_7_LAEUFE:
            if not _table_exists(connection, name):
                connection.execute(anweisung)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (7,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v8(connection: sqlite3.Connection) -> None:
    """Antwort-Mails und `lauf_schritte` ohne Pflicht-Lauf (A1), atomar.

    Der Umbau braucht kein `PRAGMA foreign_keys = OFF` (das gilt innerhalb einer
    Transaktion ohnehin nicht): Keine Tabelle verweist auf `lauf_schritte`, das Loeschen
    und Umbenennen beruehrt also keinen Fremdschluessel. Ob umgebaut werden muss, zeigt
    die Tabelle selbst (`lauf_id` noch NOT NULL), nicht der Versionsvermerk."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        if not _table_exists(connection, "antwort_mails"):
            connection.execute(_MIGRATION_8_ANTWORT_MAILS)
        if _lauf_id_ist_pflicht(connection):
            _lauf_schritte_umbauen(connection)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (8,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v9(connection: sqlite3.Connection) -> None:
    """Not-Aus und Tagesuebersichten (A2), atomar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        for name, anweisung in _MIGRATION_9:
            if not _table_exists(connection, name):
                connection.execute(anweisung)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (9,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _initialize_v10(connection: sqlite3.Connection) -> None:
    """Portal-Laeufe und Portal-Ereignisse (Portal-Abgabe), atomar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        for name, anweisung in _MIGRATION_10:
            if not _table_exists(connection, name):
                connection.execute(anweisung)
        for anweisung in _MIGRATION_10_INDIZES:
            connection.execute(anweisung)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (10,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


# Selbst-Fenster: Modus des Laufs, Phase des Fensters, Grund fuers Selbst-Bewerben und
# Fehlercode des letzten Fuellversuchs. Nur ADD COLUMN, nie Umbau.
_MIGRATION_11_SPALTEN: tuple[tuple[str, str], ...] = (
    (
        "modus",
        "TEXT NOT NULL DEFAULT 'formular' CHECK (modus IN ('formular', 'selbst'))",
    ),
    (
        "fenster_phase",
        "TEXT CHECK (fenster_phase IS NULL OR fenster_phase IN ('seite', 'fuellt', 'gefuellt'))",
    ),
    ("selbst_grund", "TEXT"),
    ("fuell_fehler", "TEXT"),
)


def _initialize_v11(connection: sqlite3.Connection) -> None:
    """Spalten fuer das Selbst-Fenster an `portal_laeufe`, atomar und wiederholbar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        vorhanden = {row["name"] for row in connection.execute("PRAGMA table_info(portal_laeufe)")}
        for name, definition in _MIGRATION_11_SPALTEN:
            if name not in vorhanden:
                connection.execute(f"ALTER TABLE portal_laeufe ADD COLUMN {name} {definition}")
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (11,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


# Rueckmeldung zum Anschreiben (Schema 12): `lauf_schritte` kennt den Schritt
# `ueberarbeiten`. Er gehoert wie `auswerten` zu keinem Lauf, braucht aber eine
# Bewerbung und das Feedback-Ereignis (`feedback_event_id`), auf das er antwortet. SQLite
# kann CHECKs nicht nachtraeglich aendern, also Umbau; Spaltenreihenfolge wie in Schema 8,
# die neue Spalte steht am Ende.
_MIGRATION_12_LAUF_SCHRITTE = """
CREATE TABLE lauf_schritte_neu (
  schritt_id INTEGER PRIMARY KEY AUTOINCREMENT,
  lauf_id TEXT REFERENCES laeufe(lauf_id),
  art TEXT NOT NULL CHECK (art IN ('auswahl','schreiben','auswerten','ueberarbeiten')),
  application_id TEXT REFERENCES applications(application_id),
  begonnen_am TEXT NOT NULL,
  beendet_am TEXT,
  ausgang TEXT CHECK (ausgang IN ('ok','fehler','kontingent','zeitlimit')),
  exit_code INTEGER,
  dauer_s REAL,
  modellaufrufe INTEGER,
  pruefrunden INTEGER NOT NULL DEFAULT 0,
  feedback_event_id INTEGER REFERENCES events(event_id),
  CHECK ((art IN ('auswerten','ueberarbeiten')) = (lauf_id IS NULL)),
  CHECK ((art = 'ueberarbeiten') = (feedback_event_id IS NOT NULL)),
  CHECK (art != 'ueberarbeiten' OR application_id IS NOT NULL)
)
"""


def _initialize_v12(connection: sqlite3.Connection) -> None:
    """`lauf_schritte` mit Schritt `ueberarbeiten` und `feedback_event_id`, atomar und
    wiederholbar. Ob umgebaut werden muss, zeigt die Tabelle selbst (Spalte fehlt), nicht
    der Versionsvermerk. Keine Tabelle verweist auf `lauf_schritte`, das Loeschen und
    Umbenennen beruehrt also keinen Fremdschluessel."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        vorhanden = {row["name"] for row in connection.execute("PRAGMA table_info(lauf_schritte)")}
        if "feedback_event_id" not in vorhanden:
            _lauf_schritte_fuer_12_umbauen(connection)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (12,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


# Direkte Adresse des Bewerbungsformulars (Schema 13) und ihre Art. Beide Spalten stehen
# zusammen oder fehlen zusammen. Nur ADD COLUMN, nie Umbau.
_MIGRATION_13_SPALTEN: tuple[tuple[str, str], ...] = (
    (
        "formular_adresse",
        """TEXT CHECK (formular_adresse IS NULL OR
    (substr(formular_adresse, 1, 8) = 'https://' AND length(formular_adresse) <= 2000))""",
    ),
    (
        "formular_adresse_art",
        """TEXT CHECK (
    (formular_adresse_art IS NULL OR formular_adresse_art IN ('formular', 'system', 'link'))
    AND ((formular_adresse IS NULL) = (formular_adresse_art IS NULL)))""",
    ),
)


def _initialize_v13(connection: sqlite3.Connection) -> None:
    """Formular-Adresse und Art an `portal_laeufe`, atomar und wiederholbar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        vorhanden = {row["name"] for row in connection.execute("PRAGMA table_info(portal_laeufe)")}
        for name, definition in _MIGRATION_13_SPALTEN:
            if name not in vorhanden:
                connection.execute(f"ALTER TABLE portal_laeufe ADD COLUMN {name} {definition}")
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (13,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


# Anzeige-Pruefungen (Schema 14): je Pruefung der Anzeige einer Bewerbung eine Zeile, nur
# anhaengen. Die Reihe gilt fuer die Bewerbung ueber alle Fassungen; `fassung` wird nur
# mitgeschrieben. Die CHECKs sind die zweite Verteidigungslinie hinter `vermerken`.
_MIGRATION_14 = (
    """
    CREATE TABLE IF NOT EXISTS anzeige_pruefungen (
      pruefung_id INTEGER PRIMARY KEY AUTOINCREMENT,
      application_id TEXT NOT NULL REFERENCES applications(application_id),
      fassung INTEGER NOT NULL,
      adresse TEXT NOT NULL CHECK (substr(adresse, 1, 8) = 'https://' AND length(adresse) <= 2000),
      geprueft_am TEXT NOT NULL,
      ergebnis TEXT NOT NULL CHECK (ergebnis IN ('online', 'weg', 'unklar')),
      code TEXT NOT NULL CHECK (length(code) BETWEEN 1 AND 40)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS anzeige_pruefungen_bewerbung
      ON anzeige_pruefungen(application_id, pruefung_id)
    """,
)


def _initialize_v14(connection: sqlite3.Connection) -> None:
    """Tabelle `anzeige_pruefungen`, atomar und wiederholbar."""

    try:
        connection.execute("BEGIN IMMEDIATE")
        for anweisung in _MIGRATION_14:
            connection.execute(anweisung)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (14,),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _lauf_schritte_fuer_12_umbauen(connection: sqlite3.Connection) -> None:
    """Wie `_lauf_schritte_umbauen`: neue Tabelle, Zeilen samt `schritt_id` kopieren,
    AUTOINCREMENT-Zaehler uebernehmen, alte loeschen, neue umbenennen - in der
    Transaktion des Aufrufers. `feedback_event_id` bleibt bei allen alten Zeilen NULL."""

    zaehler = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'lauf_schritte'"
    ).fetchone()
    connection.execute(_MIGRATION_12_LAUF_SCHRITTE)
    connection.execute(
        """
        INSERT INTO lauf_schritte_neu (
          schritt_id, lauf_id, art, application_id, begonnen_am, beendet_am,
          ausgang, exit_code, dauer_s, modellaufrufe, pruefrunden
        )
        SELECT schritt_id, lauf_id, art, application_id, begonnen_am, beendet_am,
               ausgang, exit_code, dauer_s, modellaufrufe, pruefrunden
        FROM lauf_schritte ORDER BY schritt_id
        """
    )
    if zaehler is not None:
        gesetzt = connection.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'lauf_schritte_neu'",
            (zaehler["seq"],),
        )
        if gesetzt.rowcount == 0:  # leere Tabelle: noch kein Zaehler angelegt
            connection.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('lauf_schritte_neu', ?)",
                (zaehler["seq"],),
            )
    connection.execute("DROP TABLE lauf_schritte")
    connection.execute("ALTER TABLE lauf_schritte_neu RENAME TO lauf_schritte")


def _lauf_id_ist_pflicht(connection: sqlite3.Connection) -> bool:
    return any(
        row["name"] == "lauf_id" and row["notnull"] == 1
        for row in connection.execute("PRAGMA table_info(lauf_schritte)")
    )


def _lauf_schritte_umbauen(connection: sqlite3.Connection) -> None:
    """Neue Tabelle anlegen, alle Zeilen samt `schritt_id` kopieren, die alte loeschen,
    die neue umbenennen - in der Transaktion des Aufrufers. Der Zaehler von
    AUTOINCREMENT zieht mit um: Eine Nummer, die schon vergeben war (auch wenn ihre
    Zeile fehlt), wird nicht neu vergeben."""

    zaehler = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'lauf_schritte'"
    ).fetchone()
    connection.execute(_MIGRATION_8_LAUF_SCHRITTE)
    connection.execute(
        """
        INSERT INTO lauf_schritte_neu (
          schritt_id, lauf_id, art, application_id, begonnen_am, beendet_am,
          ausgang, exit_code, dauer_s, modellaufrufe, pruefrunden
        )
        SELECT schritt_id, lauf_id, art, application_id, begonnen_am, beendet_am,
               ausgang, exit_code, dauer_s, modellaufrufe, pruefrunden
        FROM lauf_schritte ORDER BY schritt_id
        """
    )
    if zaehler is not None:
        gesetzt = connection.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'lauf_schritte_neu'",
            (zaehler["seq"],),
        )
        if gesetzt.rowcount == 0:  # leere Tabelle: noch kein Zaehler angelegt
            connection.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('lauf_schritte_neu', ?)",
                (zaehler["seq"],),
            )
    connection.execute("DROP TABLE lauf_schritte")
    connection.execute("ALTER TABLE lauf_schritte_neu RENAME TO lauf_schritte")


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        is not None
    )


def _has_live_approval_binding_with_null(connection: sqlite3.Connection) -> bool:
    return (
        connection.execute(
            """
        SELECT 1 FROM approvals
        WHERE consumed_at IS NULL AND revoked_at IS NULL
          AND (
                application_id IS NULL
             OR run_id IS NULL
             OR stage IS NULL
             OR artifact_version IS NULL
             OR binding_sha256 IS NULL
             OR approved_decision IS NULL
          )
        LIMIT 1
        """
        ).fetchone()
        is not None
    )


def _has_exact_live_approval_index(connection: sqlite3.Connection) -> bool:
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
        (_LIVE_APPROVAL_INDEX,),
    ).fetchone()
    return (
        sql is not None
        and "".join(sql["sql"].split()).upper() == _LIVE_APPROVAL_INDEX_NORMALIZED_SQL
    )


def _schema_object_exists(connection: sqlite3.Connection, name: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?", (name,)
        ).fetchone()
        is not None
    )
