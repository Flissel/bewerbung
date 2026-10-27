from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[1]
BOT = _REPO / "deploy" / "bot"
# Alle Dienste aus dem Image der Zentrale (H4 bringt den Versanddienst dazu).
ZENTRALE = ("zentrale-ui", "zentrale-tick", "versand")


def _compose() -> dict:
    return yaml.safe_load((BOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _regeln(pfad: Path) -> list[str]:
    return [
        zeile.strip()
        for zeile in pfad.read_text(encoding="utf-8").splitlines()
        if zeile.strip() and not zeile.lstrip().startswith("#")
    ]


def test_compose_bindet_nur_an_loopback_und_trennt_die_netze() -> None:
    compose = _compose()
    dienste = compose["services"]

    assert compose["name"] == "bewerbung-bot"
    # job-scraper (Meilenstein 2) bleibt; seine Definition prueft
    # deploy/bot/job-scraper/test/betrieb.test.mjs.
    assert set(dienste) == {"zentrale-ui", "zentrale-tick", "versand", "job-scraper"}
    for name in ZENTRALE:
        dienst = dienste[name]
        assert dienst["container_name"].startswith("bewerbung-")
        assert dienst["restart"] == "unless-stopped"
        assert dienst["read_only"] is True
        assert dienst["cap_drop"] == ["ALL"]
        assert dienst["security_opt"] == ["no-new-privileges:true"]
        # init raeumt per SIGKILL beendete soffice.bin-Prozesse ab (render.py).
        assert dienst["init"] is True
        # Kein Profil: `up -d` startet beide; kein user-Eintrag: es gilt USER
        # aus dem Dockerfile (nie root).
        assert "profiles" not in dienst
        assert "user" not in dienst
        # read_only-Wurzel: /tmp ist der einzige beschreibbare Ort neben /daten
        # (LibreOffice-Profil und HOME je Aufruf, render.py).
        assert "/tmp" in [str(eintrag).split(":")[0] for eintrag in dienst["tmpfs"]]
        for port in dienst.get("ports", []):
            assert str(port).startswith("127.0.0.1:")
    assert dienste["zentrale-ui"]["ports"] == ["127.0.0.1:18765:8765"]
    assert "ports" not in dienste["zentrale-tick"]
    assert "ports" not in dienste["versand"]
    # Das Image entsteht nur lokal (build bei zentrale-ui), nie aus einer Registry.
    assert dienste["zentrale-tick"]["pull_policy"] == "never"
    assert dienste["versand"]["pull_policy"] == "never"
    assert dienste["zentrale-ui"]["networks"] == ["bewerbung-ui"]
    # Der Tick erreicht den Versanddienst ueber das interne Netz; der Dienst hat
    # dazu ein eigenes Netz nach draussen (SMTP zu smtp.gmail.com).
    assert dienste["zentrale-tick"]["networks"] == ["bewerbung-tick", "bewerbung-versand"]
    assert dienste["versand"]["networks"] == ["bewerbung-versand", "bewerbung-versand-aus"]
    assert compose["networks"] == {
        "bewerbung-scraper": {"name": "bot-scraper-netz"},
        "bewerbung-ui": {"name": "bewerbung-ui"},
        "bewerbung-tick": {"name": "bewerbung-tick"},
        "bewerbung-versand": {"name": "bewerbung-versand", "internal": True},
        "bewerbung-versand-aus": {"name": "bewerbung-versand-aus"},
    }
    assert compose["volumes"] == {
        "zentrale-daten": {"name": "bewerbung-zentrale-daten"},
        "versand-daten": {"name": "bewerbung-versand-daten"},
    }


def test_tick_darf_eine_libreoffice_umwandlung_zu_ende_bringen() -> None:
    tick = _compose()["services"]["zentrale-tick"]

    # SIGTERM wartet auf den laufenden Tick. Im Versand liegen nach der Reservierung
    # die Lebenslauf-Umwandlung (render.LIBREOFFICE_TIMEOUT_S = 180) und der Aufruf
    # des Versanddienstes (DienstClient-Zeitlimit 60 s) hintereinander, dazu Luft.
    sekunden = re.fullmatch(r"(\d+)s", tick["stop_grace_period"])
    assert sekunden is not None
    assert int(sekunden.group(1)) >= 180 + 60
    assert tick["stop_grace_period"] == "330s"


def test_profil_und_vorlage_nur_lesend_und_geheimnisse_nur_im_tick() -> None:
    dienste = _compose()["services"]
    tick = dienste["zentrale-tick"]
    ui = dienste["zentrale-ui"]

    # Langform: nur lesend, und ein fehlender Ordner auf der VM laesst den Start
    # scheitern, statt dass Docker ihn leer und root-eigen anlegt.
    assert tick["volumes"] == [
        "zentrale-daten:/daten",
        {
            "type": "bind",
            "source": "/home/debian/bewerbung-bot/profil",
            "target": "/profil",
            "read_only": True,
            "bind": {"create_host_path": False},
        },
        {
            "type": "bind",
            "source": "/home/debian/bewerbung-bot/vorlagen",
            "target": "/vorlagen",
            "read_only": True,
            "bind": {"create_host_path": False},
        },
    ]
    assert ui["volumes"] == ["zentrale-daten:/daten"]
    for name in (
        "BEWERBUNG_BASIS_URL",
        "BENACHRICHTIGUNG_SMTP_USER",
        "BENACHRICHTIGUNG_SMTP_PASSWORT",
        "BENACHRICHTIGUNG_DURCHSICHT_AN",
        "BEWERBUNG_EINGANG",
    ):
        # Leer statt Pflicht: fehlt der Wert, beendet sich zentrale-tick mit
        # Exit 2 (Betriebsumgebung.aus_umgebung). ${VAR:?} braeche dagegen jeden
        # Compose-Aufruf ohne --env-file, auch den Lauf des Job-Scrapers.
        assert tick["environment"][name] == "${" + name + ":-}"
    assert tick["environment"]["BEWERBUNG_PROFILE"] == "/profil/master.yaml"
    assert tick["environment"]["BEWERBUNG_LEBENSLAUF_VORLAGE"] == "/vorlagen/lebenslauf_de.docx"
    assert tick["environment"]["BEWERBUNG_BRIEF_VORLAGE"] == "/vorlagen/briefbasis.docx"
    # H4: Schalter (Vorgabe aus), Mailtext-Vorlage, Adresse und Schluessel des Versanddienstes.
    assert tick["environment"]["BEWERBUNG_VERSAND"] == "${BEWERBUNG_VERSAND:-aus}"
    assert tick["environment"]["BEWERBUNG_VERSAND_VORLAGE"] == "/vorlagen/versand_mail.txt"
    assert tick["environment"]["VERSAND_DIENST_URL"] == "http://versand:8790"
    assert tick["environment"]["VERSAND_DIENST_KEY"] == "${VERSAND_DIENST_KEY:-}"
    assert ui["environment"] == {
        "BEWERBUNG_IM_CONTAINER": "1",
        # H1 (Pult-API): Schluessel aus bot.env, nur hier; leer = Pult geschlossen.
        "BEWERBUNG_PULT_KEY": "${BEWERBUNG_PULT_KEY:-}",
        # Nur der Schalter "1" oder leer; die Pruefadresse selbst kommt nie in die UI.
        "BEWERBUNG_DURCHSICHT_AKTIV": "${BENACHRICHTIGUNG_DURCHSICHT_AN:+1}",
    }
    assert "env_file" not in ui and "env_file" not in tick
    assert ui["command"] == [
        "bewerbung", "zentrale-start", "--host", "0.0.0.0", "--port", "8765",
        "--database", "/daten/zentrale.sqlite3", "--artifacts", "/daten/applications",
    ]
    assert tick["command"] == ["bewerbung", "zentrale-tick"]
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?\?", text) is None


def test_image_baut_libreoffice_mit_systemweiten_schriften_und_ohne_root() -> None:
    datei = (BOT / "zentrale" / "Dockerfile").read_text(encoding="utf-8")

    assert datei.splitlines()[0].startswith("#")
    assert "FROM python:3.11-slim-bookworm" in datei
    assert "libreoffice-writer-nogui" in datei
    # Systemweit, nicht unter HOME: render.py setzt HOME je Aufruf um.
    assert "COPY deploy/bot/zentrale/fonts/ /usr/share/fonts/bewerbung/" in datei
    assert "fc-cache -f" in datei
    assert 'fc-list : family | grep -q "Montserrat"' in datei
    assert 'fc-list : family | grep -q "Source Sans"' in datei
    assert "--extra ui" in datei and "--extra processing" not in datei
    # mcp fuer den Agent-Dienst (H2); sonst startet `bewerbung agent-dienst` im Image nicht.
    assert "--extra agent" in datei
    # Genau die Fassungen aus uv.lock, ohne pytest & Co.
    sync = [zeile for zeile in datei.splitlines() if "uv sync" in zeile]
    assert len(sync) == 1
    assert "--frozen" in sync[0].split() and "--no-dev" in sync[0].split()
    assert "ARG UID=1000" in datei and "ARG GID=1000" in datei
    assert "USER ${UID}:${GID}" in datei
    assert "HOME=/tmp" in datei


def test_pii_und_schriften_bleiben_ausserhalb_von_git_und_build_kontext() -> None:
    ignoriert = _regeln(_REPO / ".gitignore")
    assert "deploy/bot/zentrale/fonts/" in ignoriert
    assert "deploy/bot/.env" in ignoriert
    assert "state/" in ignoriert
    # Kein .dockerignore im Wurzelverzeichnis: ein "*" dort braeche den Bau
    # von container/compose.yml. BuildKit liest <Dockerfile>.dockerignore.
    assert not (_REPO / ".dockerignore").exists()
    kontext = _regeln(BOT / "zentrale" / "Dockerfile.dockerignore")
    assert kontext[0] == "*"
    for erlaubt in ("!pyproject.toml", "!uv.lock", "!src/", "!deploy/bot/zentrale/"):
        assert erlaubt in kontext
    assert not any(
        regel.startswith(("!profil", "!templates", "!state", "!.env", "!deploy/bot/.env"))
        for regel in kontext
    )
    beispiel = (BOT / ".env.beispiel").read_text(encoding="utf-8")
    zeilen = beispiel.splitlines()
    assert [z for z in zeilen if z.startswith("BENACHRICHTIGUNG_SMTP_PASSWORT=")] == [
        "BENACHRICHTIGUNG_SMTP_PASSWORT="
    ]
    # Leer: ein vergessener Wert endet in "Umgebungsvariable fehlt" (Exit 2),
    # nicht in Freigabe-Links ins Leere.
    assert [z for z in zeilen if z.startswith("BEWERBUNG_BASIS_URL=")] == ["BEWERBUNG_BASIS_URL="]
    # Der Platzhalter steht nur in einem Kommentar; ein echter Tailnet-Name
    # steht nirgends (das Repo liegt auf GitHub).
    platzhalter = "https://<rechner>.<tailnet>.ts.net:8444"
    assert [z.lstrip("# ").strip() for z in zeilen if platzhalter in z] == [platzhalter]
    assert all(z.lstrip().startswith("#") for z in zeilen if platzhalter in z)
    assert re.findall(r"\S+\.ts\.net", beispiel) == [platzhalter.removesuffix(":8444")]
    compose = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert ".ts.net" not in compose


def test_betriebsdateien_haben_lf_zeilenenden() -> None:
    for pfad in (
        BOT / "docker-compose.yml",
        BOT / ".env.beispiel",
        BOT / "zentrale" / "Dockerfile",
        BOT / "zentrale" / "Dockerfile.dockerignore",
    ):
        assert b"\r" not in pfad.read_bytes(), pfad


def test_sicherung_nutzt_online_backup_und_prueft_vor_dem_ablegen() -> None:
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    assert skript.startswith("#!/bin/bash\n")
    for teil in (
        "set -euo pipefail",
        "umask 077",
        "docker exec -i bewerbung-zentrale-tick python -",
        "quelle.backup(kopie)",
        "PRAGMA integrity_check",
        "SQLite format 3",
        "-mtime +60 -delete",
    ):
        assert teil in skript, teil
    timer = (BOT / "bewerbung-bot-sicherung.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 06,18:30:00 Europe/Berlin" in timer
    assert "Persistent=true" in timer
    dienst = (BOT / "bewerbung-bot-sicherung.service").read_text(encoding="utf-8")
    assert "User=debian" in dienst
    assert "ExecStart=/home/debian/bewerbung-bot/sichere_db.sh" in dienst
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")
    assert "E:\\Backup\\bewerbung-bot" in holen
    assert "SQLite format 3" in holen
    assert "offload-vm" in holen


def test_linux_dateien_haben_lf_zeilenenden() -> None:
    for name in (
        "sichere_db.sh",
        "bewerbung-bot-sicherung.service",
        "bewerbung-bot-sicherung.timer",
        "zentrale/Dockerfile",
    ):
        assert b"\r\n" not in (BOT / name).read_bytes(), name


COMPOSE_FEST = (
    "-p bewerbung-bot -f /home/debian/bewerbung-bot/repo/deploy/bot/docker-compose.yml"
)


def _befehle(pfad: Path) -> list[str]:
    """Skriptzeilen ohne Kommentare und Leerzeilen."""
    return [
        zeile.strip()
        for zeile in pfad.read_text(encoding="utf-8").splitlines()
        if zeile.strip() and not zeile.lstrip().startswith("#")
    ]


def test_sicherung_holt_die_kopie_per_exec_cat_und_nicht_per_docker_cp() -> None:
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    befehle = _befehle(BOT / "sichere_db.sh")

    # /tmp im Tick-Container ist ein tmpfs; `docker cp` liest daraus nichts.
    # Die Kopie wird darum als Strom aus dem Container geholt.
    assert not any(zeile.startswith("docker cp") or " docker cp " in zeile for zeile in befehle)
    assert 'docker exec bewerbung-zentrale-tick cat "$im_container" > "$teil"' in skript
    # Der Strom wird gegen den Hash der im Container geprueften Kopie gehalten.
    assert "sha256sum" in skript
    # Nie eine Kopie der Lebenden: die Quelle wird nur lesend geoeffnet.
    assert "mode=ro" in skript
    # Der Daemon ist gepinnt, auch bei Aufruf von Hand (rootloser Daemon fuer uid 1000).
    assert "DOCKER_HOST" in skript and "unix:///run/docker.sock" in skript
    # Nie Verwaltung, die Fremdes anfasst; Compose nur mit festem Projekt und Pfad.
    for verboten in ("--remove-orphans", "prune", "compose down", "docker rm", "docker stop"):
        assert verboten not in "\n".join(befehle), verboten
    for zeile in befehle:
        if "docker compose" in zeile:
            assert COMPOSE_FEST in zeile, zeile


def test_sicherung_archiviert_scraper_daten_unter_der_lauf_sperre() -> None:
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    befehle = "\n".join(_befehle(BOT / "sichere_db.sh"))

    # Dieselbe Sperrdatei, die lauf.sh des Job-Scrapers mit `flock -n` haelt.
    assert "scraper-daten" in skript
    assert ".lauf.sperre" in skript
    assert "flock -w 600" in befehle
    # Ausgang 75 bei Zeitueberschreitung wie lauf.sh; tar laeuft unter der Sperre.
    assert "-E 75" in befehle
    sperre = [zeile for zeile in _befehle(BOT / "sichere_db.sh") if "flock -w 600" in zeile]
    assert len(sperre) == 1
    assert "tar" in sperre[0]
    # Genau die Ordner und Dateien aus der Absprache.
    for teil in ("data", "portals.yml", "config", "kandidaten", "laeufe"):
        assert re.search(rf"(?<![\w./-]){re.escape(teil)}(?![\w/-])", skript), teil
    assert "scraper-daten-$stempel.tar.gz" in skript
    # Pruefung: abgeschnittenes gzip und kaputtes tar fallen auf.
    assert "gzip -t" in skript
    assert "tar -tzf" in skript
    # 60 Tage auf der VM, auch fuer die Archive.
    assert re.search(r"-name 'scraper-daten-\*\.tar\.gz' -mtime \+60 -delete", skript)
    assert re.search(r"-name 'zentrale-\*\.sqlite3\.gz' -mtime \+60 -delete", skript)
    # Personenbezogen: Rechte 600/700.
    assert "chmod 700 sicherung" in skript
    assert "chmod 600" in skript


def test_sicherung_legt_pruefsummen_vor_dem_artefakt_ab() -> None:
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")

    # Die Windows-Seite vergleicht gegen <datei>.sha256; die Datei muss da sein,
    # sobald das Artefakt sichtbar wird.
    assert ".sha256" in skript
    ablage = skript[skript.index("lege_ab()"):]
    assert ablage.index(".sha256") < ablage.index('mv "$1" "$2"')
    assert "-name '*.sha256' -mtime +60 -delete" in skript


def test_dienst_pinnt_den_docker_daemon_und_hat_eine_obergrenze() -> None:
    dienst = (BOT / "bewerbung-bot-sicherung.service").read_text(encoding="utf-8")
    zeilen = [z.strip() for z in dienst.splitlines()]

    # Auf der VM laeuft neben dem System-Daemon ein rootloser fuer uid 1000.
    assert "Environment=DOCKER_HOST=unix:///run/docker.sock" in zeilen
    assert "Type=oneshot" in zeilen
    assert "Requires=docker.service" in zeilen and "After=docker.service" in zeilen
    # flock wartet bis 10 Minuten; ein haengendes docker exec darf nicht ewig laufen.
    assert any(z.startswith("TimeoutStartSec=") for z in zeilen)
    for verboten in ("--remove-orphans", "prune", "compose down"):
        assert verboten not in dienst, verboten
    for zeile in zeilen:
        if "docker compose" in zeile:
            assert COMPOSE_FEST in zeile, zeile


def test_timer_liegt_hinter_dem_scraper_und_bleibt_persistent() -> None:
    timer = (BOT / "bewerbung-bot-sicherung.timer").read_text(encoding="utf-8")
    scraper = (BOT / "job-scraper" / "bewerbung-scraper.timer").read_text(encoding="utf-8")

    assert "OnCalendar=*-*-* 06:00:00 Europe/Berlin" in scraper
    assert "OnCalendar=*-*-* 06,18:30:00 Europe/Berlin" in timer
    assert "WantedBy=timers.target" in timer
    assert re.search(r"^RandomizedDelaySec=\d+min$", timer, re.MULTILINE)


def test_windows_abholung_holt_beide_artefakte_und_prueft_pruefsummen() -> None:
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")

    assert "zentrale-*.sqlite3.gz" in holen
    assert "scraper-daten-*.tar.gz" in holen
    # Pruefsumme der VM gegen die geholte Datei.
    assert ".sha256" in holen
    assert "Get-FileHash" in holen and "SHA256" in holen
    # Der Kopf der Datenbank und der eines tar-Archivs.
    assert "SQLite format 3" in holen
    assert "ustar" in holen
    # Nie etwas auf der VM loeschen: ssh/scp lesen nur (ls/find/cat-artige Aufrufe).
    aufrufe = re.findall(r"& (?:ssh|scp)[^\n]*", holen)
    assert aufrufe
    for aufruf in aufrufe:
        assert not re.search(r"\brm\b|\bunlink\b|-delete|\bmv\b", aufruf), aufruf
    # Ein Jahr lokal.
    assert "AddDays(-365)" in holen


def test_pull_skript_ist_reines_ascii() -> None:
    # Windows PowerShell 5.1 liest eine Datei ohne BOM als ANSI; darum nur ASCII.
    holen = (BOT / "sicherung_holen.ps1").read_bytes()
    assert all(byte < 128 for byte in holen)


HERMES_DATEIEN = (
    "claw/Dockerfile",
    "claw/treiber.py",
    "claw/config.yaml",
    "claw/auftraege/auswahl.md",
    "claw/auftraege/schreiben.md",
    "shim/Dockerfile",
    "shim/start.sh",
    "shim/shim_huelle.py",
    "shim/agent_budget.yaml",
    "shim/fremd_uebertragen.ps1",
)


def test_hermes_und_shim_dateien_haben_lf_zeilenenden() -> None:
    """H2: Alles unter claw/ und shim/ laeuft im Linux-Container (COPY, dann direkt
    ausgefuehrt); ein CR im Shebang waere dort kein gueltiger Interpreterpfad."""
    for name in HERMES_DATEIEN:
        daten = (BOT / name).read_bytes()
        assert daten, name
        assert b"\r" not in daten, name


def test_shim_uebertragungsskript_ist_reines_ascii() -> None:
    # Windows PowerShell 5.1 liest eine Datei ohne BOM als ANSI; darum nur ASCII.
    skript = (BOT / "shim" / "fremd_uebertragen.ps1").read_bytes()
    assert all(byte < 128 for byte in skript)


def test_tick_meldet_seine_gesundheit_ueber_den_herzschlag() -> None:
    """M3: Ohne Healthcheck bleibt ein haengender oder dauernd scheiternder
    Tick unsichtbar; die Schleife schreibt dazu nach jedem Tick einen
    Herzschlag unter /tmp (zentrale/herzschlag.py)."""
    tick = _compose()["services"]["zentrale-tick"]
    pruefung = tick["healthcheck"]

    assert pruefung["test"] == ["CMD", "python", "-m", "bewerbung.zentrale.herzschlag"]
    assert pruefung["retries"] >= 1
    for schluessel in ("interval", "timeout", "start_period"):
        assert re.fullmatch(r"\d+s", pruefung[schluessel]), schluessel
    # Der erste Herzschlag kommt nach dem ersten Tick - mit LibreOffice-Erststart
    # (render.LIBREOFFICE_TIMEOUT_S = 180 s) und Zustellung.
    assert int(pruefung["start_period"][:-1]) >= 240
    # Schleife und Pruefung nutzen denselben Standardpfad unter /tmp (tmpfs).
    assert "BEWERBUNG_HERZSCHLAG" not in tick["environment"]


# --- I3 und Task-20-Punkte (finale Fix-Runde M3) -------------------------------------


def test_sicherung_archiviert_die_artefakte_der_zentrale_als_strom() -> None:
    """I3: /daten/applications (PDFs, Verarbeitungsergebnisse) fehlte in der
    Sicherung; die Datenbank bindet beide per Hash, neu bauen geht nicht."""
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    befehle = "\n".join(_befehle(BOT / "sichere_db.sh"))

    # Ohne die Bauordner der Werkstatt (.anschreiben-*): sie entstehen und
    # verschwinden waehrend eines Ticks. Die Ordner stehen in "$ordner[@]"
    # (applications, dazu eingang, sobald es ihn gibt; siehe unten).
    assert (
        "docker exec bewerbung-zentrale-tick tar --exclude='.anschreiben-*' "
        '-C /daten -czf - "${ordner[@]}" > "$art_teil"'
        in befehle
    )
    assert 'ziel_art="sicherung/artefakte-$stempel.tar.gz"' in befehle
    # Wie die anderen Arten: erst vollstaendig lesen, dann mit .sha256 ablegen.
    assert 'gzip -t "$art_teil" && tar -tzf "$art_teil"' in befehle
    assert "grep -qx 'applications/'" in befehle
    assert 'lege_ab "$art_teil" "$ziel_art"' in befehle
    assert re.search(r"-name 'artefakte-\*\.tar\.gz' -mtime \+60 -delete", befehle)
    # Der falsche Kommentar ("PDFs lassen sich neu bauen") ist weg.
    assert "bleiben aussen vor" not in skript
    assert "lassen sich aus den" not in skript


def test_artefakt_archiv_versucht_es_nach_tar_exit_1_genau_einmal_neu() -> None:
    """Re-Review: Schreibt ein Tick waehrend des Archivs (neue Fassung,
    Anschreiben.pdf, processing.json), endet GNU tar mit Exit 1 ("file changed
    as we read it"). Dann ein zweiter Versuch, erst danach scheitert die Stufe;
    jeder andere Exit-Code scheitert sofort."""
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    befehle = _befehle(BOT / "sichere_db.sh")
    funktion = skript[skript.index("sichere_artefakte() {"):skript.index("sichere_scraper_daten() {")]
    zeilen = [z for z in befehle if z in funktion]

    assert "for versuch in 1 2; do" in zeilen
    assert any(z.endswith('> "$art_teil" || rc=$?') and "tar --exclude=" in z for z in zeilen)
    assert 'if [ "$rc" -eq 1 ] && [ "$versuch" -eq 1 ]; then' in zeilen
    assert sum("docker exec bewerbung-zentrale-tick tar" in z for z in zeilen) == 1
    # Der falsche Kommentar ("fuegt hoechstens einen Ordner hinzu") ist weg.
    assert "hoechstens einen Ordner" not in skript


def test_sicherung_stempelt_mit_sekunden() -> None:
    befehle = _befehle(BOT / "sichere_db.sh")

    assert "stempel=$(date -u +%Y-%m-%dT%H%M%SZ)" in befehle


def test_sicherung_laeuft_alle_stufen_und_endet_mit_dem_ersten_fehler() -> None:
    """Task 20: eine gescheiterte Stufe (etwa die Datenbank) darf die Archive
    nicht verhindern; der Ausgang nennt die erste gescheiterte Stufe."""
    befehle = _befehle(BOT / "sichere_db.sh")
    text = "\n".join(befehle)

    stufen = [z for z in befehle if z.startswith("stufe ")]
    assert stufen == [
        "stufe sichere_datenbank",
        "stufe sichere_artefakte",
        "stufe sichere_scraper_daten",
    ]
    assert befehle[-1] == 'exit "$erster_fehler"'
    # Eigene Subshell mit eigenem errexit, nicht in einer ||-Liste (dort
    # schaltet bash errexit auch in der Subshell ab).
    assert '( set -e; "$1" )' in befehle
    assert not re.search(r'\( set -e; "\$1" \)\s*\|\|', text)
    assert "set +e" in befehle and befehle.count("set -e") == 1
    # 75 (Sperre) kommt aus der Scraper-Stufe, nicht als sofortiges Ende des Skripts.
    funktion = text[text.index("sichere_scraper_daten() {"):text.index("stufe() {")]
    assert "exit 75" in funktion


def test_windows_abholung_holt_auch_die_artefakte_mit_sekundenstempel() -> None:
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")

    assert "-name 'artefakte-*.tar.gz'" in holen
    assert r"$stempelMuster = '\d{4}-\d{2}-\d{2}T\d{6}Z'" in holen
    assert r'Muster = "^artefakte-($stempelMuster)\.tar\.gz$"' in holen
    assert r"artefakte-.+\.tar\.gz" in holen  # Aufbewahrung ein Jahr


def test_windows_abholung_beschraenkt_die_rechte_des_zielordners() -> None:
    """Task 20: der Zielordner auf E: erbte die Rechte der Datenplatte."""
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")
    befehle = _befehle(BOT / "sicherung_holen.ps1")

    (icacls,) = [z for z in befehle if z.startswith("& icacls")]
    assert "/inheritance:r" in icacls and "/grant:r" in icacls
    gewaehrt = re.findall(r"\*(\$\{ich\}|S-1-[0-9-]+):\(OI\)\(CI\)F", icacls)
    assert gewaehrt == ["${ich}", "S-1-5-18", "S-1-5-32-544"]
    assert "/grant " not in icacls and "/remove" not in icacls
    assert "WindowsIdentity]::GetCurrent().User.Value" in holen
    # Vor dem ersten Zugriff auf die VM, im try: ein Fehler landet in holen.log.
    rumpf = holen[holen.index("\ntry {"):]
    assert rumpf.index("Set-NurEigeneRechte $Ziel") < rumpf.index("& ssh")


def test_windows_abholung_meldet_veraltete_sicherungen() -> None:
    """Task 20: Exit 1, wenn die neueste Sicherung einer Art aelter als 36
    Stunden ist - auch wenn das Abholen selbst gelang."""
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")

    assert "$hoechstalterStunden = 36" in holen
    assert "[DateTime]::UtcNow.AddHours(-$hoechstalterStunden)" in holen
    assert "\"yyyy-MM-dd'T'HHmmss'Z'\"" in holen
    for art in ("Datenbank", "Artefakt", "Scraper"):
        assert f"Name = '{art}'" in holen
    rumpf = holen[holen.index("\ntry {"):]
    assert rumpf.index("$probleme += @(Get-Veraltet)") < rumpf.index("if ($probleme.Count)")
    assert "Veraltet: neueste" in holen


def test_durchsicht_adresse_ist_leer_und_steht_nirgends_im_repo() -> None:
    """Task 24: Die Pruefadresse steht nur in ~/bewerbung-bot/bot.env auf der
    VM. Im Repo bleibt der Wert leer (= Durchsicht aus), und nur zentrale-tick
    bekommt die Variable."""
    dienste = _compose()["services"]
    assert dienste["zentrale-tick"]["environment"]["BENACHRICHTIGUNG_DURCHSICHT_AN"] == (
        "${BENACHRICHTIGUNG_DURCHSICHT_AN:-}"
    )
    assert "BENACHRICHTIGUNG_DURCHSICHT_AN" not in dienste["zentrale-ui"]["environment"]
    beispiel = (BOT / ".env.beispiel").read_text(encoding="utf-8")
    zeilen = beispiel.splitlines()
    assert [z for z in zeilen if z.startswith("BENACHRICHTIGUNG_DURCHSICHT_AN")] == [
        "BENACHRICHTIGUNG_DURCHSICHT_AN="
    ]
    # Ein Kommentar erklaert die Variable, nennt aber keine Adresse.
    index = zeilen.index("BENACHRICHTIGUNG_DURCHSICHT_AN=")
    assert zeilen[index - 1].startswith("#")
    kommentar = "\n".join(zeilen[max(0, index - 8) : index])
    assert "Durchsicht" in kommentar
    for text in (beispiel, (BOT / "docker-compose.yml").read_text(encoding="utf-8")):
        assert re.search(r"[^\s@:]+@[^\s@]+\.[A-Za-z]", text) is None


def test_pult_schluessel_nur_in_der_ui_und_leer_im_beispiel() -> None:
    """H1, Task 3: Die Pult-API (/api/pult) laeuft in zentrale-ui. Der Schluessel
    steht nur in bot.env auf der VM; das Beispiel zeigt ihn leer (= Pult
    geschlossen), erklaert ihn und nennt keinen echten Wert. zentrale-tick
    braucht ihn nicht und bekommt ihn nicht."""
    dienste = _compose()["services"]
    assert dienste["zentrale-ui"]["environment"]["BEWERBUNG_PULT_KEY"] == (
        "${BEWERBUNG_PULT_KEY:-}"
    )
    assert "BEWERBUNG_PULT_KEY" not in dienste["zentrale-tick"]["environment"]
    assert "BEWERBUNG_DURCHSICHT_AKTIV" not in dienste["zentrale-tick"]["environment"]
    assert "BEWERBUNG_PULT_KEY" not in dienste["job-scraper"]["environment"]
    # Der Schalter erbt nur "gesetzt oder nicht": ${VAR:+1} liefert 1 oder leer.
    assert dienste["zentrale-ui"]["environment"]["BEWERBUNG_DURCHSICHT_AKTIV"] == (
        "${BENACHRICHTIGUNG_DURCHSICHT_AN:+1}"
    )
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert [z for z in zeilen if z.startswith("BEWERBUNG_PULT_KEY")] == ["BEWERBUNG_PULT_KEY="]
    index = zeilen.index("BEWERBUNG_PULT_KEY=")
    assert zeilen[index - 1].startswith("#")
    kommentar = "\n".join(zeilen[max(0, index - 10) : index])
    assert "sales-claw" in kommentar and "BEWERBUNG_PULT_KEY" in kommentar
    assert "Zufall" in kommentar and "leer" in kommentar.lower()
    assert "zentrale-tick" in kommentar
    # Der Kopf zaehlt auf, was zentrale-tick liest (leer = Exit 2, ausser ...). Den
    # Pult-Schluessel liest der Tick nicht; er steht dort nicht.
    kopf = zeilen[: next(i for i, z in enumerate(zeilen) if z and not z.startswith("#"))]
    assert "BEWERBUNG_PULT_KEY" not in "\n".join(kopf)


def test_eingang_ist_optional_und_nur_im_tick() -> None:
    """M4 Teil 1, Task 6: Die Eingangswurzel fuer Antworten der Pruefenden.
    Leer = Eingang aus; nur zentrale-tick liest das Postfach. Der Wert gehoert
    in bot.env (Task 7: /daten/eingang, ausserhalb von /daten/applications)."""
    dienste = _compose()["services"]
    assert dienste["zentrale-tick"]["environment"]["BEWERBUNG_EINGANG"] == (
        "${BEWERBUNG_EINGANG:-}"
    )
    assert "BEWERBUNG_EINGANG" not in dienste["zentrale-ui"]["environment"]
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert [z for z in zeilen if z.startswith("BEWERBUNG_EINGANG")] == ["BEWERBUNG_EINGANG="]
    index = zeilen.index("BEWERBUNG_EINGANG=")
    kommentar = "\n".join(zeilen[max(0, index - 8) : index])
    assert zeilen[index - 1].startswith("#")
    assert "/daten/eingang" in kommentar and "IMAP" in kommentar


def test_alle_zentrale_dienste_nutzen_das_image_von_meilenstein_5() -> None:
    """Final-Review I2: der Bau erzeugt `bewerbung-bot/zentrale:m5`. Stuende in
    Compose noch `:m4`, startete `up -d` das alte Image (pull_policy: never)
    oder der Bau ueberschriebe den Tag des Rueckfall-Images. UI, Tick und
    Versanddienst teilen sich dasselbe Image."""
    dienste = _compose()["services"]

    assert ZENTRALE == ("zentrale-ui", "zentrale-tick", "versand")
    for name in ZENTRALE:
        assert dienste[name]["image"] == "bewerbung-bot/zentrale:m5", name
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "zentrale:m3" not in text and "zentrale:m4" not in text


def test_sicherung_archiviert_auch_die_anhaenge_aus_dem_eingang() -> None:
    """Final-Review M4: Die Anhaenge der Pruefenden liegen unter /daten/eingang
    (BEWERBUNG_EINGANG, Task 7). Nach einer Wiederherstellung staenden ihre
    Zeilen in der Datenbank, die Dateien fehlten, und bekannte Message-IDs holt
    der Eingang nie wieder. Den Ordner gibt es erst nach dem ersten Abruf: ein
    fehlender ist kein Fehler, ein archivierter wird wie applications/ geprueft."""
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    befehle = _befehle(BOT / "sichere_db.sh")
    funktion = skript[skript.index("sichere_artefakte() {"):skript.index("sichere_scraper_daten() {")]
    zeilen = [z for z in befehle if z in funktion]

    assert "ordner=(applications)" in zeilen
    assert "if docker exec bewerbung-zentrale-tick test -d /daten/eingang; then" in zeilen
    assert "ordner+=(eingang)" in zeilen
    assert zeilen.index("ordner=(applications)") < next(
        index for index, z in enumerate(zeilen) if "docker exec bewerbung-zentrale-tick tar" in z
    )
    # Archiviert, dann auch vorhanden: sonst nichts ablegen.
    assert any("grep -qx 'eingang/'" in z for z in zeilen)
    assert "/daten/eingang" in skript[: skript.index("set -euo pipefail")]


# --- H4 Task 3: Versanddienst ------------------------------------------------------------


def test_versandpasswort_und_konto_stehen_nur_im_versanddienst() -> None:
    """Das Gmail-Versandpasswort (und das Versandkonto) gibt es in genau einem
    Container: `versand`. Nicht in der UI, nicht im Tick, nicht im Scraper, und
    im Compose-Text nur in dessen Umgebung."""
    compose = _compose()
    dienste = compose["services"]
    for name in ("VERSAND_SMTP_PASSWORT", "VERSAND_SMTP_USER"):
        for dienst, definition in dienste.items():
            erwartet = dienst == "versand"
            assert (name in json.dumps(definition)) is erwartet, (name, dienst)
        assert dienste["versand"]["environment"][name] == "${" + name + ":-}"
        # Auch kein Kommentar, keine Anker, kein zweiter Ort in der Datei.
        zeilen = [z for z in _regeln(BOT / "docker-compose.yml") if name in z]
        assert zeilen == [f"{name}: ${{{name}:-}}"], zeilen
        text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
        assert text.count(name) == 2, name  # Schluessel und Verweis in derselben Zeile
    # Das Benachrichtigungs-Passwort bleibt allein im Tick (M3) und kommt nicht in den Versand.
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in json.dumps(dienste["versand"])
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" in json.dumps(dienste["zentrale-tick"])
    # Probeadresse und Dienstschluessel: die Probeadresse nur im Dienst, der Schluessel
    # in Tick und Dienst (er schuetzt den Weg dazwischen) und sonst nirgends.
    for dienst, definition in dienste.items():
        assert ("VERSAND_PROBE_AN" in json.dumps(definition)) is (dienst == "versand"), dienst
        assert ("VERSAND_DIENST_KEY" in json.dumps(definition)) is (
            dienst in {"versand", "zentrale-tick"}
        ), dienst


def test_versanddienst_ist_abgeschottet_und_gesund() -> None:
    compose = _compose()
    versand = compose["services"]["versand"]

    assert versand["command"] == ["bewerbung", "versand-dienst"]
    assert versand["environment"]["VERSAND_DATEN"] == "/daten"
    # Mit dem Compose-Muster der anderen Dienste: Wurzel nur lesend, kein Zugriff aufs
    # Host-Netz, keine Rechte; beschreibbar sind nur /daten (eigenes Volume) und /tmp.
    assert versand["read_only"] is True
    assert versand["cap_drop"] == ["ALL"]
    assert versand["security_opt"] == ["no-new-privileges:true"]
    assert versand["volumes"] == ["versand-daten:/daten"]
    # Kein Host-Port, genau zwei Netze. `bewerbung-versand` ist intern (kein Weg nach
    # draussen) und verbindet nur Tick und Dienst; `bewerbung-versand-aus` ist das
    # einzige Netz mit Ausgang (SMTP, Port 465) und gehoert dem Dienst allein.
    assert "ports" not in versand and "expose" not in versand
    assert versand["networks"] == ["bewerbung-versand", "bewerbung-versand-aus"]
    netze = compose["networks"]
    assert netze["bewerbung-versand"]["internal"] is True
    assert "internal" not in netze["bewerbung-versand-aus"]
    for netz, erwartet in (
        ("bewerbung-versand", ["versand", "zentrale-tick"]),
        ("bewerbung-versand-aus", ["versand"]),
    ):
        haengen = [
            name
            for name, dienst in compose["services"].items()
            if netz in dienst.get("networks", [])
        ]
        assert sorted(haengen) == erwartet, netz
    # Der Tick hat keinen Weg ueber das Ausgangsnetz des Dienstes.
    assert "bewerbung-versand-aus" not in compose["services"]["zentrale-tick"]["networks"]
    # Wie der Tick: SIGTERM laesst eine laufende Mail (SMTP-Zeitlimit 30 s) zu Ende kommen,
    # /tmp ist ein kleines tmpfs.
    assert versand["stop_grace_period"] == "60s"
    assert versand["tmpfs"] == ["/tmp:size=64m"]
    # Die Wurzel des Dienstes ist nicht das Datenvolume der Zentrale.
    assert "zentrale-daten:/daten" not in versand["volumes"]
    # Kein Profil, keine Vorlagen, keine Datenbank der Zentrale im Dienst.
    for fremd in ("/profil", "/vorlagen", "BEWERBUNG_DATABASE", "BEWERBUNG_PROFILE"):
        assert fremd not in json.dumps(versand), fremd
    # Healthcheck ueber GET /healthz ohne Schluessel, wie bei der UI.
    pruefung = versand["healthcheck"]
    assert pruefung["test"][:3] == ["CMD", "python", "-c"]
    assert "http://127.0.0.1:8790/healthz" in pruefung["test"][3]
    assert pruefung["retries"] >= 1
    for schluessel in ("interval", "timeout", "start_period"):
        assert re.fullmatch(r"\d+s", pruefung[schluessel]), schluessel
    # Der Tick findet den Dienst unter dem Namen des Compose-Dienstes und demselben Port.
    assert compose["services"]["zentrale-tick"]["environment"]["VERSAND_DIENST_URL"] == (
        "http://versand:8790"
    )


def test_versand_eintraege_im_beispiel_sind_leer_und_erklaert() -> None:
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()

    assert [z for z in zeilen if z.startswith("BEWERBUNG_VERSAND=")] == ["BEWERBUNG_VERSAND=aus"]
    for name in ("VERSAND_SMTP_USER", "VERSAND_SMTP_PASSWORT", "VERSAND_PROBE_AN", "VERSAND_DIENST_KEY"):
        # Leer: die echten Werte stehen nur in bot.env auf der VM.
        assert [z for z in zeilen if z.startswith(name + "=")] == [name + "="], name
        # Jeder Eintrag steht in einem Block, der mit einem Kommentar beginnt (Konto
        # und Passwort teilen sich einen).
        anfang = zeilen.index(name + "=")
        while zeilen[anfang - 1].strip():
            anfang -= 1
        assert zeilen[anfang].startswith("#"), name
    kommentar = "\n".join(zeilen)
    assert "EIGENES App-Passwort" in kommentar and "Benachrichtigungs-Passwort" in kommentar
    assert "versand-probe" in kommentar
    # Keine echte E-Mail-Adresse im Beispiel (Probe- und Versandadresse stehen nur auf der VM).
    assert re.search(r"[^\s@:]+@[^\s@]+\.[A-Za-z]", kommentar) is None
