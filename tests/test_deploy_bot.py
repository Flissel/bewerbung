from __future__ import annotations

import re
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[1]
BOT = _REPO / "deploy" / "bot"
ZENTRALE = ("zentrale-ui", "zentrale-tick")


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
    assert set(dienste) == {"zentrale-ui", "zentrale-tick", "job-scraper"}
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
        for port in dienst.get("ports", []):
            assert str(port).startswith("127.0.0.1:")
    assert dienste["zentrale-ui"]["ports"] == ["127.0.0.1:18765:8765"]
    assert "ports" not in dienste["zentrale-tick"]
    assert dienste["zentrale-ui"]["networks"] == ["bewerbung-ui"]
    assert dienste["zentrale-tick"]["networks"] == ["bewerbung-tick"]
    assert compose["networks"] == {
        "bewerbung-scraper": {"name": "bot-scraper-netz"},
        "bewerbung-ui": {"name": "bewerbung-ui"},
        "bewerbung-tick": {"name": "bewerbung-tick"},
    }
    assert compose["volumes"] == {"zentrale-daten": {"name": "bewerbung-zentrale-daten"}}


def test_tick_darf_eine_libreoffice_umwandlung_zu_ende_bringen() -> None:
    tick = _compose()["services"]["zentrale-tick"]

    # render.LIBREOFFICE_TIMEOUT_S = 180; SIGTERM wartet auf den laufenden Tick.
    sekunden = re.fullmatch(r"(\d+)s", tick["stop_grace_period"])
    assert sekunden is not None
    assert int(sekunden.group(1)) >= 200


def test_profil_und_vorlage_nur_lesend_und_geheimnisse_nur_im_tick() -> None:
    dienste = _compose()["services"]
    tick = dienste["zentrale-tick"]
    ui = dienste["zentrale-ui"]

    assert "/home/debian/bewerbung-bot/profil:/profil:ro" in tick["volumes"]
    assert "/home/debian/bewerbung-bot/vorlagen:/vorlagen:ro" in tick["volumes"]
    for name in (
        "BEWERBUNG_BASIS_URL",
        "BENACHRICHTIGUNG_SMTP_USER",
        "BENACHRICHTIGUNG_SMTP_PASSWORT",
    ):
        # Leer statt Pflicht: fehlt der Wert, beendet sich zentrale-tick mit
        # Exit 2 (Betriebsumgebung.aus_umgebung). ${VAR:?} braeche dagegen jeden
        # Compose-Aufruf ohne --env-file, auch den Lauf des Job-Scrapers.
        assert tick["environment"][name] == "${" + name + ":-}"
    assert tick["environment"]["BEWERBUNG_PROFILE"] == "/profil/master.yaml"
    assert tick["environment"]["BEWERBUNG_LEBENSLAUF_VORLAGE"] == "/vorlagen/lebenslauf_de.docx"
    assert ui["environment"] == {"BEWERBUNG_IM_CONTAINER": "1"}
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
    # Platzhalter statt des echten Tailnet-Namens: das Repo liegt auf GitHub.
    assert [z for z in zeilen if z.startswith("BEWERBUNG_BASIS_URL=")] == [
        "BEWERBUNG_BASIS_URL=https://<rechner>.<tailnet>.ts.net:8444"
    ]


def test_betriebsdateien_haben_lf_zeilenenden() -> None:
    for pfad in (
        BOT / "docker-compose.yml",
        BOT / ".env.beispiel",
        BOT / "zentrale" / "Dockerfile",
        BOT / "zentrale" / "Dockerfile.dockerignore",
    ):
        assert b"\r" not in pfad.read_bytes(), pfad
