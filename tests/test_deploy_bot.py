from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[1]
BOT = _REPO / "deploy" / "bot"
# Dienste der Zentrale ohne Profil: `up -d` startet sie (H4 brachte den Versanddienst dazu).
ZENTRALE = ("zentrale-ui", "zentrale-tick", "versand")
# H2: Dienste im Profil `hermes`; `up -d` startet sie nicht, nur `--profile hermes up -d`.
HERMES = ("agent", "shim", "claw")
# Alles, was aus dem Image der Zentrale laeuft: die drei Dienste oben und der Agent-Dienst.
ZENTRALE_IMAGE = (*ZENTRALE, "agent")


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
    # H2 bringt agent, shim und claw im Profil `hermes` dazu (eigene Tests unten).
    assert set(dienste) == {"zentrale-ui", "zentrale-tick", "versand", "job-scraper", "portal", *HERMES}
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
        # H2: intern (Treiber, Shim und Agent-Dienst unter sich) und je ein Ausgang.
        "bewerbung-agent": {"name": "bewerbung-agent", "internal": True},
        "bewerbung-agent-aus": {"name": "bewerbung-agent-aus"},
        "bewerbung-shim-aus": {"name": "bewerbung-shim-aus"},
        # Portal-Abgabe: Ausgang des Browsers und das externe Fenster-Netz.
        # Festes Subnetz fuer die Netzsperre (portal-sperre.sh, test_deploy_portal_sperre.py).
        "bewerbung-portal-aus": {
            "name": "bewerbung-portal-aus",
            "ipam": {"config": [{"subnet": "10.231.42.0/24"}]},
        },
        "bewerbung-fenster": {"external": True, "name": "bewerbung-fenster"},
    }
    assert compose["volumes"] == {
        "zentrale-daten": {"name": "bewerbung-zentrale-daten"},
        "versand-daten": {"name": "bewerbung-versand-daten"},
        "claw-daten": {"name": "bewerbung-claw-daten"},
        "portal-auftraege": {"name": "bewerbung-portal-auftraege"},
        "portal-meldungen": {"name": "bewerbung-portal-meldungen"},
        "portal-profil": {"name": "bewerbung-portal-profil"},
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
        "portal-auftraege:/portal/auftraege",
        "portal-meldungen:/portal/meldungen:ro",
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
    # Die Meldungen nur lesend (R61: das Pult prueft auf unverarbeitete Meldungen).
    assert ui["volumes"] == [
        "zentrale-daten:/daten",
        "portal-auftraege:/portal/auftraege",
        "portal-meldungen:/portal/meldungen:ro",
    ]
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
    # A2: Autonomie (Vorgabe aus) und Not-Aus aus bot.env (Vorgabe leer = aus), bei Tick und UI gleich.
    assert tick["environment"]["BEWERBUNG_AUTONOM"] == "${BEWERBUNG_AUTONOM:-aus}"
    assert tick["environment"]["BEWERBUNG_NOT_AUS"] == "${BEWERBUNG_NOT_AUS:-}"
    assert ui["environment"] == {
        "BEWERBUNG_IM_CONTAINER": "1",
        # H1 (Pult-API): Schluessel aus bot.env, nur hier; leer = Pult geschlossen.
        "BEWERBUNG_PULT_KEY": "${BEWERBUNG_PULT_KEY:-}",
        # A1 (Eingangs-API): eigener Schluessel aus bot.env, nur hier; leer = Eingang zu.
        "BEWERBUNG_EINGANG_KEY": "${BEWERBUNG_EINGANG_KEY:-}",
        # Nur der Schalter "1" oder leer; die Pruefadresse selbst kommt nie in die UI.
        "BEWERBUNG_DURCHSICHT_AKTIV": "${BENACHRICHTIGUNG_DURCHSICHT_AN:+1}",
        # A2: dieselben zwei Schalter wie beim Tick (das Pult zeigt Autonomie und Not-Aus).
        "BEWERBUNG_AUTONOM": "${BEWERBUNG_AUTONOM:-aus}",
        "BEWERBUNG_NOT_AUS": "${BEWERBUNG_NOT_AUS:-}",
        # Portal-Abgabe: Schalter und Auftragsordner (die UI legt nur Auftraege ab), dazu der
        # Meldungsordner nur lesend (R61: kein Fenster bei unverarbeiteten Meldungen).
        "BEWERBUNG_PORTAL": "${BEWERBUNG_PORTAL:-aus}",
        "BEWERBUNG_PORTAL_AUFTRAEGE": "/portal/auftraege",
        "BEWERBUNG_PORTAL_MELDUNGEN": "/portal/meldungen",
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
    # des Portal-Containers (deploy/bot, Profil `portal`). BuildKit liest <Dockerfile>.dockerignore.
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
    "claw/auftraege/auswerten.md",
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


def test_eingang_schluessel_nur_in_zentrale_ui_und_leer_im_beispiel() -> None:
    """A1, Task 2: Die Eingangs-API (/api/eingang, Kopf X-Eingang-Key) laeuft in
    zentrale-ui. Ihr Schluessel ist ein eigener, nie der Pult-Schluessel, und steht nur
    in bot.env auf der VM; das Beispiel zeigt ihn leer (= Eingang zu) und erklaert ihn.
    Kein anderer Dienst bekommt ihn: weder Tick, Versand und Scraper noch Hermes."""
    dienste = _compose()["services"]

    for name, definition in dienste.items():
        erwartet = name == "zentrale-ui"
        assert ("BEWERBUNG_EINGANG_KEY" in json.dumps(definition)) is erwartet, name
    umgebung = dienste["zentrale-ui"]["environment"]
    assert umgebung["BEWERBUNG_EINGANG_KEY"] == "${BEWERBUNG_EINGANG_KEY:-}"
    assert umgebung["BEWERBUNG_EINGANG_KEY"] != umgebung["BEWERBUNG_PULT_KEY"]
    # Der IMAP-Ordner des Ticks (BEWERBUNG_EINGANG) ist eine andere Variable und bleibt dort.
    assert "BEWERBUNG_EINGANG" not in umgebung
    assert dienste["zentrale-tick"]["environment"]["BEWERBUNG_EINGANG"] == "${BEWERBUNG_EINGANG:-}"
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert [z for z in zeilen if z.startswith("BEWERBUNG_EINGANG_KEY")] == [
        "BEWERBUNG_EINGANG_KEY="
    ]
    index = zeilen.index("BEWERBUNG_EINGANG_KEY=")
    assert zeilen[index - 1].startswith("#")
    kommentar = "\n".join(zeilen[max(0, index - 12) : index])
    assert "Felix erzeugt den Wert selbst" in kommentar
    assert "openssl rand -hex 32" in kommentar
    assert "sales-claw" in kommentar and "BEWERBUNG_EINGANG_KEY" in kommentar
    assert "X-Eingang-Key" in kommentar and "zentrale-ui" in kommentar
    # Nicht der Pult-Schluessel, und leer heisst: jede Eingangsroute antwortet 503.
    assert "Pult-Schl" in kommentar and "503" in kommentar
    # Der Kopf der Datei zaehlt auf, was zentrale-tick liest; dieser Schluessel gehoert nicht dazu.
    kopf = zeilen[: next(i for i, z in enumerate(zeilen) if z and not z.startswith("#"))]
    assert "BEWERBUNG_EINGANG_KEY" not in "\n".join(kopf)
    # Kein echter Wert im Beispiel: keine lange Hex-Folge.
    assert re.search(r"[0-9a-f]{32}", "\n".join(zeilen)) is None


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
    # "BEWERBUNG_EINGANG=" mit dem Gleichheitszeichen: BEWERBUNG_EINGANG_KEY (A1) ist eine
    # andere Variable.
    assert [z for z in zeilen if z.startswith("BEWERBUNG_EINGANG=")] == ["BEWERBUNG_EINGANG="]
    index = zeilen.index("BEWERBUNG_EINGANG=")
    kommentar = "\n".join(zeilen[max(0, index - 8) : index])
    assert zeilen[index - 1].startswith("#")
    assert "/daten/eingang" in kommentar and "IMAP" in kommentar


def test_alle_zentrale_dienste_nutzen_das_image_von_a1() -> None:
    """Final-Review I2 (M5), fortgeschrieben fuer A1: der Bau erzeugt
    `bewerbung-bot/zentrale:m7` (Schema 8, Eingangs-API, Agent-Dienst, mcp). Stuende in
    Compose noch `:m6`, startete `up -d` das alte Image (pull_policy: never) oder der Bau
    ueberschriebe den Tag des Rueckfall-Images; `/healthz` meldete bei einem
    Image-Mix 503 (Schema 8 gegen 7). UI, Tick, Versanddienst und Agent-Dienst teilen sich
    dasselbe Image und wechseln gleichzeitig."""
    dienste = _compose()["services"]

    assert ZENTRALE_IMAGE == ("zentrale-ui", "zentrale-tick", "versand", "agent")
    for name in ZENTRALE_IMAGE:
        assert dienste[name]["image"] == "bewerbung-bot/zentrale:m7", name
    # Gebaut wird es genau einmal (zentrale-ui); die anderen drei nehmen es nur.
    assert "build" in dienste["zentrale-ui"]
    for name in ("zentrale-tick", "versand", "agent"):
        assert "build" not in dienste[name], name
        assert dienste[name]["pull_policy"] == "never", name
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    for alt in ("m3", "m4", "m5", "m6"):
        assert f"zentrale:{alt}" not in text, alt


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


# --- H2 Task 9: Hermes-Dienste (agent, shim, claw) im Profil `hermes` ------------------------


def _bind_lesend(quelle: str, ziel: str) -> dict:
    """Bind-Mount in Langform: nur lesend, und ein fehlender Ordner laesst den Start
    scheitern, statt dass Docker ihn leer und root-eigen anlegt."""
    return {
        "type": "bind",
        "source": quelle,
        "target": ziel,
        "read_only": True,
        "bind": {"create_host_path": False},
    }


def _haengen_an(compose: dict, netz: str) -> list[str]:
    return sorted(
        name for name, dienst in compose["services"].items() if netz in dienst.get("networks", [])
    )


def test_hermes_dienste_im_profil_und_ohne_ports() -> None:
    """Hermes laeuft nur mit `--profile hermes`: `up -d` (und der Timer des
    Job-Scrapers) laesst agent, shim und claw aus. Alle drei ohne Host-Port, ohne
    Docker-Socket, ohne Sonderrechte am Host."""
    dienste = _compose()["services"]

    for name in HERMES:
        dienst = dienste[name]
        assert dienst["profiles"] == ["hermes"], name
        assert dienst["container_name"] == f"bewerbung-{name}", name
        assert dienst["restart"] == "unless-stopped", name
        assert dienst["cap_drop"] == ["ALL"], name
        assert dienst["security_opt"] == ["no-new-privileges:true"], name
        # Nur ueber Netze erreichbar; kein Host-Port, auch nicht an Loopback.
        assert "ports" not in dienst and "expose" not in dienst, name
        # Es gilt USER aus dem Dockerfile bzw. (claw) der Nutzerwechsel von s6-overlay.
        assert "user" not in dienst, name
        for verboten in ("privileged", "network_mode", "pid", "ipc", "devices", "volumes_from"):
            assert verboten not in dienst, (name, verboten)
        assert "docker.sock" not in json.dumps(dienst), name
    # Die Dienste der Zentrale bleiben im Standardlauf; der Scraper hat sein eigenes Profil.
    for name in ZENTRALE:
        assert "profiles" not in dienste[name], name
    assert dienste["job-scraper"]["profiles"] == ["job"]


def test_agent_dienst_ist_gehaertet_und_gesund() -> None:
    agent = _compose()["services"]["agent"]

    assert agent["command"] == [
        "bewerbung", "agent-dienst", "--host", "0.0.0.0", "--port", "8770",
    ]
    # init raeumt soffice.bin ab (die Werkzeuge rendern mit LibreOffice wie der Tick).
    assert agent["init"] is True
    # Wurzel nur lesend; beschreibbar sind /daten (Volume der Zentrale) und /tmp
    # (LibreOffice-Profil und HOME je Aufruf, dazu der Zwischenspeicher fuer Impressen).
    assert agent["read_only"] is True
    assert agent["tmpfs"] == ["/tmp:size=512m"]
    assert agent["environment"]["BEWERBUNG_IM_CONTAINER"] == "1"
    # Healthcheck ueber GET /healthz ohne Schluessel (503 bei Image-Mix oder altem Schema).
    pruefung = agent["healthcheck"]
    assert pruefung["test"][:3] == ["CMD", "python", "-c"]
    assert "http://127.0.0.1:8770/healthz" in pruefung["test"][3]
    assert pruefung["retries"] >= 1
    for schluessel in ("interval", "timeout", "start_period"):
        assert re.fullmatch(r"\d+s", pruefung[schluessel]), schluessel


def test_claw_nur_am_internen_agentennetz_und_skills_nur_lesend() -> None:
    compose = _compose()
    claw = compose["services"]["claw"]

    # Kein Weg nach draussen: das einzige Netz ist intern.
    assert claw["networks"] == ["bewerbung-agent"]
    assert compose["networks"]["bewerbung-agent"]["internal"] is True
    # Eigenes Volume fuer Hermes (HERMES_HOME), die Skills des Repos nur lesend.
    assert claw["volumes"] == ["claw-daten:/opt/data", "../../skills:/skills:ro"]
    assert "/skills:ro" in claw["volumes"][1]
    # Weder Daten der Zentrale noch Profil, Vorlagen, Kandidaten, Scraper-Daten oder Docker-Socket.
    gesamt = json.dumps(claw)
    for fremd in (
        "zentrale-daten", "versand-daten", "/profil", "/vorlagen", "/kandidaten",
        "scraper-daten", "docker.sock", "/daten",
    ):
        assert fremd not in gesamt, fremd
    # s6-overlay (/init als Prozess 1) wechselt den Nutzer: genau die dafuer noetigen Rechte.
    assert claw["cap_add"] == ["CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"]
    # Kein `init: true`: Docker-init waere Prozess 1 und s6-overlay verweigerte den Start.
    assert "init" not in claw
    assert claw["depends_on"] == ["agent", "shim"]
    assert claw["build"] == {
        "context": "./claw",
        "args": {"HERMES_IMAGE": "bewerbung-bot/hermes-agent:fcbdeca1"},
    }
    assert claw["image"] == "bewerbung-bot/claw:a1"
    assert claw["environment"] == {
        "AGENT_URL": "http://agent:8770",
        "BEWERBUNG_AGENT_KEY": "${BEWERBUNG_AGENT_KEY:-}",
        "HERMES_UID": "1000",
        "HERMES_GID": "1000",
    }


def test_claw_image_traegt_den_tag_von_a1() -> None:
    """A1 bringt einen neuen Skill-Stand und neue Werkzeuge (antworten_lesen, antwort_einordnen):
    Der Bau der Pruefstufe `h2` ueberschriebe sonst das Image, auf das der Rueckweg zeigt. Der Tag
    steht nur einmal in Compose, und `h2` kommt dort nirgends mehr vor."""
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert text.count("bewerbung-bot/claw:") == 1
    assert "bewerbung-bot/claw:a1" in text
    assert "claw:h2" not in text


def test_ausgang_nur_fuer_shim_und_agent() -> None:
    """Shim (Anthropic) und Agent-Dienst (Impressum-Seiten) sind die einzigen mit
    Weg nach draussen, je ueber ein eigenes Netz; Hermes (claw) hat keinen."""
    compose = _compose()
    dienste, netze = compose["services"], compose["networks"]

    assert netze["bewerbung-agent"] == {"name": "bewerbung-agent", "internal": True}
    assert netze["bewerbung-agent-aus"] == {"name": "bewerbung-agent-aus"}
    assert netze["bewerbung-shim-aus"] == {"name": "bewerbung-shim-aus"}
    assert dienste["agent"]["networks"] == ["bewerbung-agent", "bewerbung-agent-aus"]
    assert dienste["shim"]["networks"] == ["bewerbung-agent", "bewerbung-shim-aus"]
    assert _haengen_an(compose, "bewerbung-agent") == ["agent", "claw", "shim"]
    assert _haengen_an(compose, "bewerbung-agent-aus") == ["agent"]
    assert _haengen_an(compose, "bewerbung-shim-aus") == ["shim"]
    # Wer an einem Netz ohne `internal` haengt, kommt nach draussen: nur diese zwei.
    mit_ausgang = {
        name
        for name in HERMES
        if any(not netze[netz].get("internal") for netz in dienste[name]["networks"])
    }
    assert mit_ausgang == {"agent", "shim"}
    # Die Netze der Zentrale und des Scrapers bleiben ohne Hermes-Dienst, und die neuen
    # ohne Dienst der Zentrale: der Tick erreicht den Agent-Dienst nicht und umgekehrt.
    neue = {"bewerbung-agent", "bewerbung-agent-aus", "bewerbung-shim-aus"}
    for name in (*ZENTRALE, "job-scraper"):
        assert not neue & set(dienste[name]["networks"]), name
    for name in HERMES:
        assert set(dienste[name]["networks"]) <= neue, name


def test_agent_liest_profil_vorlagen_kandidaten_nur_lesend() -> None:
    agent = _compose()["services"]["agent"]

    # Das Datenvolume der Zentrale ist beschreibbar (Ereignisse, Fakten, Notizen); Profil,
    # Vorlagen und Kandidaten des Scrapers nur lesend, ohne Anlegen leerer Ordner.
    assert agent["volumes"] == [
        "zentrale-daten:/daten",
        _bind_lesend("/home/debian/bewerbung-bot/profil", "/profil"),
        _bind_lesend("/home/debian/bewerbung-bot/vorlagen", "/vorlagen"),
        _bind_lesend("/home/debian/bewerbung-bot/scraper-daten/kandidaten", "/kandidaten"),
    ]
    assert agent["environment"] == {
        "BEWERBUNG_IM_CONTAINER": "1",
        "BEWERBUNG_DATABASE": "/daten/zentrale.sqlite3",
        "BEWERBUNG_PROFILE": "/profil/master.yaml",
        "BEWERBUNG_KANDIDATEN": "/kandidaten",
        "BEWERBUNG_BRIEF_VORLAGE": "/vorlagen/briefbasis.docx",
        "BEWERBUNG_AGENT_KEY": "${BEWERBUNG_AGENT_KEY:-}",
    }
    # Nie die ganzen Scraper-Daten (Verlauf, Portale): nur der Ordner der Kandidaten.
    for eintrag in agent["volumes"][1:]:
        assert eintrag["read_only"] is True
        assert eintrag["source"] != "/home/debian/bewerbung-bot/scraper-daten"


def test_agentschluessel_nur_in_agent_und_claw_und_leer_im_beispiel() -> None:
    """Der Schluessel (Kopf X-Agent-Key) gilt nur zwischen agent und claw. Er steht in
    bot.env auf der VM; das Beispiel zeigt ihn leer und erklaert ihn."""
    dienste = _compose()["services"]

    for name, definition in dienste.items():
        erwartet = name in {"agent", "claw"}
        assert ("BEWERBUNG_AGENT_KEY" in json.dumps(definition)) is erwartet, name
    for name in ("agent", "claw"):
        assert dienste[name]["environment"]["BEWERBUNG_AGENT_KEY"] == "${BEWERBUNG_AGENT_KEY:-}"
    # Der Agent-Dienst bekommt den Pult-Schluessel (Freigabe) nicht.
    assert "BEWERBUNG_PULT_KEY" not in json.dumps(dienste["agent"])
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert [z for z in zeilen if z.startswith("BEWERBUNG_AGENT_KEY")] == ["BEWERBUNG_AGENT_KEY="]
    index = zeilen.index("BEWERBUNG_AGENT_KEY=")
    assert zeilen[index - 1].startswith("#")
    kommentar = "\n".join(zeilen[max(0, index - 10) : index])
    assert "Felix erzeugt den Wert selbst" in kommentar
    assert "openssl rand -hex 32" in kommentar
    assert "agent" in kommentar and "claw" in kommentar
    # Leer: der Agent-Dienst antwortet auf jeden Aufruf mit 503 (ausser /healthz).
    assert "503" in kommentar
    # Der Kopf der Datei zaehlt auf, was zentrale-tick liest; der Agentenschluessel gehoert nicht dazu.
    kopf = zeilen[: next(i for i, z in enumerate(zeilen) if z and not z.startswith("#"))]
    assert "BEWERBUNG_AGENT_KEY" not in "\n".join(kopf)


def test_kein_versand_oder_benachrichtigungsgeheimnis_in_hermes_diensten() -> None:
    """Nichts geht ohne Freigabe hinaus: agent, shim und claw haben weder
    Versand- noch Benachrichtigungskonten, -passwoerter oder -schluessel, keinen Pult-Schluessel
    und keine Verbindung zu den Netzen von Versand und Tick."""
    compose = _compose()
    dienste = compose["services"]

    for name in HERMES:
        gesamt = json.dumps(dienste[name])
        for verboten in (
            "VERSAND", "BENACHRICHTIGUNG", "SMTP", "DURCHSICHT", "BEWERBUNG_PULT_KEY",
            "BEWERBUNG_BASIS_URL", "BEWERBUNG_EINGANG", "bewerbung-versand", "bewerbung-tick",
            "bewerbung-ui", "versand-daten",
        ):
            assert verboten not in gesamt, (name, verboten)
    # Und umgekehrt: Der Versanddienst erreicht keinen Hermes-Dienst, und die Zentrale
    # bekommt weder Agent- noch Tokenwerte.
    for name in (*ZENTRALE, "job-scraper"):
        gesamt = json.dumps(dienste[name])
        assert "BEWERBUNG_AGENT_KEY" not in gesamt, name
        assert "claude-token" not in gesamt, name


def test_token_nur_als_env_file_des_shims() -> None:
    """Der Anmelde-Token der Claude-CLI steht nur in /home/debian/bewerbung-bot/claude-token
    (0600, von Felix angelegt) und kommt als env_file in den Shim: nie als Wert in der
    Compose-Datei, in keiner Umgebung, nicht im Beispiel."""
    dienste = _compose()["services"]

    assert dienste["shim"]["env_file"] == [
        {"path": "/home/debian/bewerbung-bot/claude-token", "required": False}
    ]
    for name, definition in dienste.items():
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in definition.get("environment", {}), name
        if name != "shim":
            assert "env_file" not in definition, name
            assert "claude-token" not in json.dumps(definition), name
    # Auch kein Verweis `${CLAUDE_CODE_OAUTH_TOKEN}` und kein Wert irgendwo in der Datei
    # oder im Beispiel (Kommentare duerfen den Namen erklaeren).
    for pfad in (BOT / "docker-compose.yml", BOT / ".env.beispiel"):
        assert not [z for z in _regeln(pfad) if "CLAUDE_CODE_OAUTH_TOKEN" in z], pfad.name


def test_shim_nur_mit_werkzeugen_eigenem_budget_und_ohne_schreibrechte() -> None:
    shim = _compose()["services"]["shim"]

    # Die drei fremden Dateien liegen auf der VM und kommen als benannter Kontext `fremd`.
    assert shim["build"] == {
        "context": "./shim",
        "additional_contexts": {"fremd": "/home/debian/bewerbung-bot/shim-fremd"},
    }
    assert shim["image"] == "bewerbung-bot/shim:2.1.268"
    assert shim["environment"] == {
        "SHIM_TOOL_CALLS": "1",
        "VIBEMIND_AGENT": "bewerbung-claw",
        "VIBEMIND_BUDGET_DIR": "/budget",
    }
    # Zaehldateien des Tagesbudgets: das einzige beschreibbare Bind, ohne Anlegen des Ordners.
    assert shim["volumes"] == [
        {
            "type": "bind",
            "source": "/home/debian/bewerbung-bot/shim-budget",
            "target": "/budget",
            "bind": {"create_host_path": False},
        }
    ]
    # Wurzel nur lesend; die Claude-CLI schreibt in HOME (/home/node) und /tmp (tmpfs). Je
    # Aufruf legt sie dort ein Transkript ab; die Huelle raeumt es ab (shim_huelle.py), die
    # 256m sind Spielraum, falls einmal etwas liegen bleibt.
    assert shim["read_only"] is True
    assert shim["tmpfs"] == ["/tmp:size=256m", "/home/node:size=256m"]
    # init raeumt die Claude-CLI-Kindprozesse ab.
    assert shim["init"] is True
    pruefung = shim["healthcheck"]
    assert pruefung["test"][:3] == ["CMD", "python3", "-c"]
    assert "http://127.0.0.1:8125/v1/models" in pruefung["test"][3]
    assert pruefung["retries"] >= 1
    for schluessel in ("interval", "timeout", "start_period"):
        assert re.fullmatch(r"\d+s", pruefung[schluessel]), schluessel


def test_compose_kopf_nennt_die_hermes_dienste_und_raeumt_nichts_ab() -> None:
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    # Kommentarkopf: alles vor `name:`. Er zeigt, wie das Profil gestartet wird, und nennt
    # die drei neuen Dienste.
    kopf = text.split("\nname: ", 1)[0]
    assert "--profile hermes" in kopf
    for dienst in HERMES:
        assert re.search(rf"\b{dienst}\b", kopf), dienst
    assert "NIEMALS --remove-orphans" in kopf
    # A1: Das Profil gilt auch fuers Bauen. Ohne es baut `build` nur die Zentrale (ein Image fuer
    # ui, tick, versand und agent); claw und shim bauen nur mit `--profile hermes build`.
    assert re.search(r"#\s+Bauen:\s+\.\.\. build\b", kopf)
    assert re.search(r"#\s+Bauen:\s+\.\.\. --profile hermes build\b.*\bclaw\b", kopf)
    assert re.search(r"#\s+Start:\s+\.\.\. --profile hermes up -d\b", kopf)
    assert re.search(r"Dasselbe gilt fuer `build`: Ohne das Profil baut es nur die Zentrale", kopf)
    assert "claw:a1" in kopf
    befehle = "\n".join(_regeln(BOT / "docker-compose.yml"))
    assert "remove-orphans" not in befehle and "prune" not in befehle


# --- Portal-Container (Task 9) ---------------------------------------------

PORTAL_NETZE = {"bewerbung-portal-aus", "bewerbung-fenster"}
ENTRYPOINT = _REPO / "container" / "entrypoint.sh"


def _volumes(dienst: dict) -> list[str]:
    return [str(v) for v in dienst.get("volumes", [])]


def test_portal_dienst_hat_kein_netz_zur_zentrale() -> None:
    compose = _compose()
    dienste = compose["services"]
    portal = dienste["portal"]
    assert set(portal["networks"]) == PORTAL_NETZE
    zugeordnet = {compose["networks"][n].get("name", n) for n in portal["networks"]}
    assert zugeordnet == PORTAL_NETZE
    for name in ("zentrale-ui", "zentrale-tick", "agent", "shim", "versand"):
        namen = {compose["networks"][n].get("name", n) for n in dienste[name]["networks"]}
        assert not namen & PORTAL_NETZE, name
    # Kein anderer Dienst haengt im Fenster-Netz oder im Portal-Ausgang.
    for name, dienst in dienste.items():
        if name != "portal":
            assert not set(dienst.get("networks", [])) & PORTAL_NETZE, name


def test_portal_volumes_gerichtet() -> None:
    compose = _compose()
    dienste = compose["services"]
    assert _volumes(dienste["portal"]) == [
        "portal-auftraege:/auftraege:ro",
        "portal-meldungen:/meldungen",
        "portal-profil:/profil",
    ]
    tick = _volumes(dienste["zentrale-tick"])
    assert "portal-auftraege:/portal/auftraege" in tick
    assert "portal-meldungen:/portal/meldungen:ro" in tick
    ui = _volumes(dienste["zentrale-ui"])
    assert "portal-auftraege:/portal/auftraege" in ui
    # Das Pult liest die Meldungen nur (Dateinamen, R61): kein Fenster, solange der Tick eine
    # Meldung des Laufs noch nicht verarbeitet hat. Das Profil des Workers sieht es nie.
    assert [v for v in ui if "portal-meldungen" in v] == ["portal-meldungen:/portal/meldungen:ro"]
    assert not any("portal-profil" in v for v in ui)
    namen = compose["volumes"]
    assert namen["portal-auftraege"]["name"] == "bewerbung-portal-auftraege"
    assert namen["portal-meldungen"]["name"] == "bewerbung-portal-meldungen"
    assert namen["portal-profil"]["name"] == "bewerbung-portal-profil"


def test_portal_dienst_haertung() -> None:
    portal = _compose()["services"]["portal"]
    assert portal["profiles"] == ["portal"]
    assert portal["container_name"] == "bewerbung-portal"
    assert portal["restart"] == "unless-stopped"
    assert portal["init"] is True
    assert portal["shm_size"] == "1gb"
    assert portal["cap_drop"] == ["ALL"]
    assert portal["security_opt"] == ["no-new-privileges:true"]
    assert "ports" not in portal
    env = portal["environment"]
    assert env["PORTAL_AUFTRAEGE"] == "/auftraege"
    assert env["PORTAL_MELDUNGEN"] == "/meldungen"
    assert env["PORTAL_PROFIL"] == "/profil"
    assert env["PORTAL_INTERNE_NAMEN"] == "sales-ui,bewerbung-portal,zentrale-ui"
    test = " ".join(portal["healthcheck"]["test"])
    assert "127.0.0.1" in test and "6080" in test


def test_portal_tick_und_ui_umgebung() -> None:
    dienste = _compose()["services"]
    tick = dienste["zentrale-tick"]["environment"]
    assert tick["BEWERBUNG_PORTAL"] == "${BEWERBUNG_PORTAL:-aus}"
    assert tick["BEWERBUNG_PORTAL_AUFTRAEGE"] == "/portal/auftraege"
    assert tick["BEWERBUNG_PORTAL_MELDUNGEN"] == "/portal/meldungen"
    assert tick["BEWERBUNG_PORTAL_EMAIL"] == "${BEWERBUNG_PORTAL_EMAIL:-}"
    ui = dienste["zentrale-ui"]["environment"]
    assert ui["BEWERBUNG_PORTAL"] == "${BEWERBUNG_PORTAL:-aus}"
    assert ui["BEWERBUNG_PORTAL_AUFTRAEGE"] == "/portal/auftraege"
    assert ui["BEWERBUNG_PORTAL_MELDUNGEN"] == "/portal/meldungen"  # nur lesend (R61)
    assert "BEWERBUNG_PORTAL_EMAIL" not in ui


def test_fenster_netz_ist_extern() -> None:
    netze = _compose()["networks"]
    assert netze["bewerbung-fenster"] == {"external": True, "name": "bewerbung-fenster"}
    assert netze["bewerbung-portal-aus"]["name"] == "bewerbung-portal-aus"
    assert not netze["bewerbung-portal-aus"].get("internal", False)


def test_portal_fensterschluessel_nur_per_umgebung_und_nie_pflicht() -> None:
    compose = _compose()
    env = compose["services"]["portal"]["environment"]
    assert env["PORTAL_FENSTER_SCHLUESSEL"] == "${PORTAL_FENSTER_SCHLUESSEL:-}"
    text = (BOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert re.search(r"\$\{PORTAL_FENSTER_SCHLUESSEL:?\?", text) is None
    for name, dienst in compose["services"].items():
        if name != "portal":
            assert "PORTAL_FENSTER_SCHLUESSEL" not in str(dienst.get("environment", {})), name


def test_env_beispiel_portal_werte() -> None:
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert [z for z in zeilen if z.startswith("PORTAL_FENSTER_SCHLUESSEL=")] == [
        "PORTAL_FENSTER_SCHLUESSEL="
    ]
    assert [z for z in zeilen if z.startswith("BEWERBUNG_PORTAL=")] == ["BEWERBUNG_PORTAL=aus"]
    assert [z for z in zeilen if z.startswith("BEWERBUNG_PORTAL_EMAIL=")] == [
        "BEWERBUNG_PORTAL_EMAIL="
    ]


def test_playwright_ist_fest_gepinnt() -> None:
    daten = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert daten["project"]["optional-dependencies"]["portal"] == ["playwright==1.62.0"]


def test_alte_compose_datei_ist_weg() -> None:
    assert not (_REPO / "container" / "compose.yml").exists()
    for pfad in (_REPO / "container").glob("*"):
        if pfad.is_file():
            assert "container/compose.yml" not in pfad.read_text(encoding="utf-8"), pfad


def test_dockerfile_portal() -> None:
    datei = (_REPO / "container" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim-bookworm" in datei
    for paket in ("xvfb", "x11vnc", "x11-xkb-utils", "fonts-dejavu-core", "fonts-liberation"):
        assert paket in datei
    assert 'pip install --no-cache-dir ".[portal]" websockify==0.12.0' in datei
    assert "python -m playwright install --with-deps chromium" in datei
    assert "ENV DISPLAY=:99" in datei and "EXPOSE 6080" in datei
    assert 'CMD ["./entrypoint.sh"]' in datei
    assert "USER portal" in datei


def test_entrypoint_ohne_web_und_mit_1280x900() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "--web" not in text
    assert "1280x900x24" in text
    assert "python -m bewerbung.portal.worker" in text
    assert "wait -n" in text


def test_entrypoint_fenster_nur_per_socket_und_mit_schluessel() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    for teil in (
        "-rfbport 0",
        "-unixsock /tmp/vnc.sock",
        "--unix-target /tmp/vnc.sock",
        "--auth-plugin bewerbung.portal.fenster_auth.BasicAusUmgebung",
        "--auth-source",
        "PORTAL_FENSTER_SCHLUESSEL",
    ):
        assert teil in text, teil
    assert "localhost:5900" not in text and "-rfbport 5900" not in text
    # x11vnc mit -localhost weist Clients am Unix-Socket nach dem Protokoll-Gruss ab (kein
    # Peer 127.0.0.1): websockify bekommt "RFB 003.008", dann EPIPE, das Fenster zeigt
    # "getrennt" (gemessen 13.11.2026 auf offload-vm). TCP bleibt durch -rfbport 0 zu.
    x11vnc = [z for z in text.splitlines() if z.lstrip().startswith("x11vnc ")]
    assert len(x11vnc) == 1, x11vnc
    assert "-localhost" not in x11vnc[0]
    assert "set -x" not in text and "set -o xtrace" not in text
    assert not [z for z in text.splitlines() if "echo" in z and "SCHLUESSEL}" in z]
    assert b"\r" not in ENTRYPOINT.read_bytes()


def _logische_zeilen(pfad: Path) -> list[str]:
    """Befehlszeilen des Skripts ohne Kommentare; Fortsetzungen (`\\` am Zeilenende) zusammengefuegt."""
    zeilen: list[str] = []
    offen = ""
    for zeile in pfad.read_text(encoding="utf-8").splitlines():
        if not offen and zeile.lstrip().startswith("#"):
            continue
        if zeile.rstrip().endswith("\\"):
            offen += zeile.rstrip()[:-1] + " "
            continue
        zeilen.append(offen + zeile)
        offen = ""
    return zeilen


def test_entrypoint_geheimnis_nie_in_der_befehlszeile_von_x11vnc_und_websockify() -> None:
    """Abnahme 13.11.2026: `--auth-source "portal:${PORTAL_FENSTER_SCHLUESSEL}"` stand in
    /proc/<pid>/cmdline von websockify, lesbar fuer jeden Prozess im Container und per `ps` auf
    dem Host. Weder x11vnc noch websockify bekommt das Geheimnis oder eine Variable, die es haelt,
    als Argument; eine Zuweisung vor dem Befehl (Umgebung des Prozesses) ist kein Argument."""
    zeilen = _logische_zeilen(ENTRYPOINT)
    traeger = {"PORTAL_FENSTER_SCHLUESSEL"}  # und jede Variable, die daraus zugewiesen wird
    for zeile in zeilen:
        zuweisung = re.match(r"\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)=(.*)", zeile)
        if zuweisung and any(re.search(rf"\$\{{?{t}\b", zuweisung.group(2)) for t in traeger):
            traeger.add(zuweisung.group(1))
    praefix = r"\s*(?:[A-Za-z_]\w*=\S*\s+)*"  # VAR=wert vor dem Befehl
    for programm in ("x11vnc", "websockify"):
        befehle = [z for z in zeilen if re.match(rf"{praefix}{programm}\s", z)]
        assert len(befehle) == 1, (programm, befehle)
        argv = re.sub(rf"^{praefix}", "", befehle[0])
        for name in traeger:
            assert not re.search(rf"\$\{{?{name}\b", argv), (programm, name, argv)
    assert len(traeger) > 1, "das Skript haelt das Geheimnis in keiner eigenen Variable?"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt")
def test_entrypoint_geheimnis_nur_in_der_umgebung_von_websockify(tmp_path: Path) -> None:
    """Kein Programm bekommt das Geheimnis als Argument. Nur websockify bekommt es, ueber seine
    Umgebung, und nennt in `--auth-source` nur den Namen der Variable; das Plugin liest es dort.
    Xvfb, x11vnc und der Worker (und damit der Browser) erben es nicht."""
    schluessel = "fenster-geheimnis-" + "k" * 24
    aufrufe = _entrypoint_mit_attrappen(tmp_path, schluessel=schluessel)

    for programm, aufruf in aufrufe.items():
        assert not any(schluessel in a for a in aufruf.argv), programm
    assert aufrufe["websockify"].umgebung.get("PORTAL_FENSTER_SCHLUESSEL") == schluessel
    for programm in ("Xvfb", "x11vnc", "python"):
        assert schluessel not in "\n".join(aufrufe[programm].umgebung.values()), programm
    argv = aufrufe["websockify"].argv
    assert argv[argv.index("--auth-source") + 1] == "PORTAL_FENSTER_SCHLUESSEL"
    modul, klasse = argv[argv.index("--auth-plugin") + 1].rsplit(".", 1)
    assert hasattr(importlib.import_module(modul), klasse)
    assert "--unix-target" in argv and "/tmp/vnc.sock" in argv
    assert aufrufe["x11vnc"].argv[aufrufe["x11vnc"].argv.index("-rfbport") + 1] == "0"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt")
def test_entrypoint_syntax_und_leerer_schluessel_schlaegt_zu(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    pruefung = subprocess.run([bash, "-n", str(ENTRYPOINT)], capture_output=True, text=True)
    assert pruefung.returncode == 0, pruefung.stderr
    # Ein falsches Xvfb im PATH: Startete der Entrypoint etwas, laege die Marke da.
    marke = tmp_path / "gestartet"
    xvfb = tmp_path / "Xvfb"
    xvfb.write_text(f"#!/bin/sh\necho x > {marke.as_posix()}\n", encoding="utf-8")
    xvfb.chmod(0o755)
    for wert in ("", None):
        env = {"PATH": f"{tmp_path.as_posix()}:/usr/bin:/bin", "DISPLAY": ":99"}
        if wert is not None:
            env["PORTAL_FENSTER_SCHLUESSEL"] = wert
        lauf = subprocess.run(
            [bash, str(ENTRYPOINT)], env=env, capture_output=True, text=True, timeout=30
        )
        assert lauf.returncode == 1
        assert "PORTAL_FENSTER_SCHLUESSEL" in lauf.stderr
        assert not marke.exists()


@dataclass
class _Aufruf:
    argv: list[str]
    umgebung: dict[str, str]
    profil_beim_start: list[str]  # Eintraege von PORTAL_PROFIL, als das Programm startete


_ATTRAPPEN = ("Xvfb", "x11vnc", "websockify", "python")


def _entrypoint_mit_attrappen(
    tmp_path: Path, *, schluessel: str = "geheim-fenster-123", profil: Path | None = None
) -> dict[str, _Aufruf]:
    """Laesst entrypoint.sh wirklich laufen, mit Attrappen fuer Xvfb, x11vnc, websockify und den
    Worker (`python`) im PATH. Jede Attrappe schreibt Argumente, Umgebung und den Inhalt des
    Profils beim Start auf und endet; Xvfb und x11vnc legen vorher ihren Socket an. Danach endet
    der Entrypoint (`wait -n`). Gibt je Programm, was es bekam."""
    bash = shutil.which("bash")
    assert bash is not None
    bin_ = tmp_path / "bin"
    log = tmp_path / "log"
    bin_.mkdir()
    log.mkdir()
    if profil is None:
        profil = tmp_path / "profil"
        profil.mkdir()
    sockets = {
        "Xvfb": 'mkdir -p /tmp/.X11-unix && : > "/tmp/.X11-unix/X${1#:}"\n',
        "x11vnc": ": > /tmp/vnc.sock\n",
    }
    for name in _ATTRAPPEN:
        ziel = (log / name).as_posix()
        skript = bin_ / name
        skript.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" > '{ziel}.argv'\n"
            f"env > '{ziel}.env'\n"
            f"ls -A \"$PORTAL_PROFIL\" > '{ziel}.profil'\n" + sockets.get(name, ""),
            encoding="utf-8",
            newline="\n",
        )
        skript.chmod(0o755)
    pfad = [str(bin_), str(Path(bash).parent)] + (["/usr/bin", "/bin"] if os.name != "nt" else [])
    anzeige = f":{4000 + os.getpid() % 5000}"  # nie die Anzeige eines echten X-Servers
    env = {
        "PATH": os.pathsep.join(pfad),
        "DISPLAY": anzeige,
        "PORTAL_FENSTER_SCHLUESSEL": schluessel,
        "PORTAL_PROFIL": profil.as_posix(),
    }
    try:
        lauf = subprocess.run(
            [bash, str(ENTRYPOINT)], env=env, capture_output=True, text=True, timeout=60
        )
    finally:
        subprocess.run(
            [bash, "-c", f'rm -f /tmp/vnc.sock "/tmp/.X11-unix/X{anzeige[1:]}" "/tmp/.X{anzeige[1:]}-lock"'],
            env={"PATH": os.pathsep.join(pfad[1:])},
            capture_output=True,
        )
    assert lauf.returncode == 1, lauf.stderr  # eine Attrappe endete, also endet der Container
    assert "ein Prozess ist beendet" in lauf.stderr, lauf.stderr
    aufrufe: dict[str, _Aufruf] = {}
    for name in _ATTRAPPEN:
        argv = (log / f"{name}.argv").read_text(encoding="utf-8").splitlines()
        umgebung = dict(
            z.split("=", 1) for z in (log / f"{name}.env").read_text(encoding="utf-8").splitlines() if "=" in z
        )
        beim_start = (log / f"{name}.profil").read_text(encoding="utf-8").splitlines()
        aufrufe[name] = _Aufruf(argv, umgebung, beim_start)
    return aufrufe


def _sperre_anlegen(pfad: Path) -> None:
    """Chromium legt SingletonLock als Symlink auf `<hostname>-<pid>` an (das Ziel gibt es nicht).
    Ohne Recht auf Symlinks (Windows) eine gewoehnliche Datei."""
    try:
        os.symlink("alter-container-4711", pfad)
    except OSError:
        pfad.write_text("alter-container-4711", encoding="utf-8")


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt")
def test_entrypoint_entfernt_alte_singleton_sperren_vor_dem_worker(tmp_path: Path) -> None:
    """Abnahme 13.11.2026: Nach `docker compose up` (neuer Container, neuer Hostname) verweigerte
    Chromium das Profil im Volume, denn SingletonLock nennt `<alter-hostname>-<pid>`; der Worker
    meldete in Schleife "Browser fuer Lauf ... nicht gestartet (TargetClosedError)". Der
    Entrypoint entfernt genau SingletonLock, SingletonCookie und SingletonSocket, bevor der Worker
    startet. Alles andere im Profil bleibt (kein Glob ueber /profil)."""
    profil = tmp_path / "profil"
    (profil / "Default").mkdir(parents=True)
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        _sperre_anlegen(profil / name)
    (profil / "SingletonAnders").write_text("bleibt", encoding="utf-8")
    (profil / "Local State").write_text("{}", encoding="utf-8")
    (profil / "Default" / "Cookies").write_text("felix", encoding="utf-8")

    aufrufe = _entrypoint_mit_attrappen(tmp_path, profil=profil)

    assert sorted(p.name for p in profil.iterdir()) == ["Default", "Local State", "SingletonAnders"]
    assert (profil / "Default" / "Cookies").read_text(encoding="utf-8") == "felix"
    assert sorted(aufrufe["python"].profil_beim_start) == ["Default", "Local State", "SingletonAnders"]


def test_dockerfile_portal_legt_mountpunkte_fuer_den_portal_nutzer_an() -> None:
    zeilen = (_REPO / "container" / "Dockerfile").read_text(encoding="utf-8").splitlines()
    befehle = [z for z in zeilen if not z.lstrip().startswith("#")]
    text = "\n".join(befehle)
    vor_user = text.split("USER portal")[0]
    # Docker legt fehlende Mountpunkte als root an; mit cap_drop ALL koennte der Worker
    # (UID 1000) dann weder Meldungen noch Browserprofil schreiben.
    assert "mkdir -p /auftraege /meldungen /profil" in vor_user
    assert "chown portal:portal /auftraege /meldungen /profil" in vor_user
    assert "useradd" in vor_user


def _befehle_ohne_kommentar(pfad: Path) -> str:
    zeilen = pfad.read_text(encoding="utf-8").splitlines()
    return "\n".join(z for z in zeilen if not z.lstrip().startswith("#"))


def test_dockerfile_zentrale_legt_die_portal_mountpunkte_fuer_den_bot_nutzer_an() -> None:
    """R47: Ohne Mountpunkt im Image legt Docker /portal/... als root an; ein neues benanntes
    Volume uebernaehme dann root als Eigentuemer, und weder die Zentrale (Auftraege) noch der
    Worker (Meldungen, gleiche UID) koennte schreiben."""
    text = _befehle_ohne_kommentar(BOT / "zentrale" / "Dockerfile")
    vor_user = text.split("USER ${UID}:${GID}")[0]
    dienste = _compose()["services"]
    ziele = sorted(
        {
            v.split(":")[1]
            for name in ("zentrale-ui", "zentrale-tick")
            for v in _volumes(dienste[name])
            if v.split(":")[1].startswith("/portal/")
        }
    )
    assert ziele == ["/portal/auftraege", "/portal/meldungen"]
    assert "mkdir -p /daten/applications /portal/auftraege /portal/meldungen" in vor_user
    assert 'chown -R "${UID}:${GID}" /daten /portal/auftraege /portal/meldungen' in vor_user


def test_portal_image_baut_mit_der_uid_und_gid_des_bots() -> None:
    """R47: Zentrale und Worker teilen die Volumes; beide Images bekommen UID/GID aus derselben
    Quelle (BOT_UID/BOT_GID, Vorgabe 1000)."""
    dienste = _compose()["services"]
    erwartet = {"UID": "${BOT_UID:-1000}", "GID": "${BOT_GID:-1000}"}
    assert dienste["zentrale-ui"]["build"]["args"] == erwartet
    assert dienste["portal"]["build"]["args"] == erwartet
    text = _befehle_ohne_kommentar(_REPO / "container" / "Dockerfile")
    assert "ARG UID=1000" in text and "ARG GID=1000" in text
    assert 'groupadd --gid "${GID}" portal' in text
    assert 'useradd --uid "${UID}" --gid "${GID}" --create-home portal' in text
    assert "--uid 1000" not in text
    # Erst nach dem Browser: Eine andere UID laedt Chromium nicht neu.
    assert text.index("ARG UID=1000") > text.index("playwright install")
    assert text.index("ARG UID=1000") < text.index("useradd")


def test_portal_readme_legt_das_fenster_netz_intern_an() -> None:
    """R49 M5: Das Fenster-Netz hat keinen Weg nach draussen; die Anleitung legt es nur intern an
    (wie der Helfer der sales-claw) und nennt die Kennung aus BOT_UID/BOT_GID."""
    text = (_REPO / "container" / "README.md").read_text(encoding="utf-8")
    assert "docker network create --internal bewerbung-fenster" in text
    assert "deploy/fenster-netz-anlegen.sh" in text
    assert re.search(r"docker network create (?!--internal )", text) is None
    assert "{{.Internal}}" in text
    assert "BOT_UID" in text and "BOT_GID" in text


def test_portal_build_kontext_ist_eine_erlaubnisliste() -> None:
    kontext = _regeln(_REPO / "container" / "Dockerfile.dockerignore")
    assert kontext[0] == "*"
    erlaubt = {r for r in kontext if r.startswith("!")}
    # Genau die COPY-Quellen des Dockerfiles.
    copy = [
        z.split()[1]
        for z in (_REPO / "container" / "Dockerfile").read_text(encoding="utf-8").splitlines()
        if z.startswith("COPY ")
    ]
    assert erlaubt == {"!" + quelle.removeprefix("./") for quelle in copy}
    assert not (_REPO / ".dockerignore").exists()
    # Kein README/Lizenzfeld im Paket, das der Bau braeuchte.
    daten = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert "readme" not in daten["project"] and "license-files" not in daten["project"]
