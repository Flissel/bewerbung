"""Netzsperre fuer den Portal-Browser (T13-Vorarbeit, R75).

Zweite, netzseitige Schicht hinter `portal/sperre.py`: festes Subnetz in der
Compose-Datei, ein iptables-Skript und eine systemd-Unit. Das Skript laeuft hier
gegen ein falsches `iptables`, das einen kleinen Regel-Speicher in einer Datei
fuehrt; so werden Reihenfolge und Idempotenz wirklich geprueft.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[1]
BOT = _REPO / "deploy" / "bot"
SKRIPT = BOT / "portal-sperre.sh"
UNIT = BOT / "bewerbung-portal-sperre.service"
SUBNETZ = "10.231.42.0/24"
ZIELE = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "127.0.0.0/8",
    "0.0.0.0/8",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
REJECT = "-j REJECT --reject-with icmp-admin-prohibited"
SHELL = shutil.which("sh") or shutil.which("bash")
braucht_shell = pytest.mark.skipif(SHELL is None, reason="keine Shell (sh/bash) da")

# Falsches iptables: eine Regel je Zeile, "KETTE ARGUMENTE". -I stellt vorn an,
# -C prueft (Exit 1 ohne Treffer), -D loescht die erste gleiche Zeile (Exit 1 ohne
# Treffer, wie das echte), -S listet eine Kette als "-A KETTE ...".
FALSCHES_IPTABLES = """\
#!/bin/sh
# Wie iptables-nft: -S gibt Regeln normalisiert aus (-d mit /32, -m udp/-m tcp nach -p);
# -C und -D erkennen die normalisierte wie die kurze Schreibweise als dieselbe Regel.
speicher="$FAKE_IPTABLES_SPEICHER"
normdatei() {
  sed -e 's/ -m \\(udp\\|tcp\\)//' \\
    -e 's/ -d \\([0-9][0-9.]*\\) / -d \\1\\/32 /' \\
    -e 's/ -p \\(udp\\|tcp\\) / -p \\1 -m \\1 /'
}
aktion="$1"
shift
gesucht=$(printf '%s\\n' "$*" | normdatei)
case "$aktion" in
  -C)
    normdatei < "$speicher" | grep -Fxq -- "$gesucht"
    ;;
  -I)
    { echo "$*"; cat "$speicher" 2>/dev/null || true; } > "$speicher.neu"
    mv "$speicher.neu" "$speicher"
    ;;
  -D)
    nummer=$(normdatei < "$speicher" | grep -nFx -- "$gesucht" | head -n 1 | cut -d: -f1)
    [ -n "$nummer" ] || exit 1
    sed "${nummer}d" "$speicher" > "$speicher.neu"
    mv "$speicher.neu" "$speicher"
    ;;
  -S)
    normdatei < "$speicher" | sed -n "s/^$1 /-A $1 /p"
    ;;
  *)
    echo "falsches iptables: unbekannte Aktion $aktion" >&2
    exit 99
    ;;
esac
"""


def _compose() -> dict:
    return yaml.safe_load((BOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _subnetz_im_skript() -> str:
    treffer = re.search(
        r'^SUBNETZ="?([0-9./]+)"?\s*$', SKRIPT.read_text(encoding="utf-8"), re.M
    )
    assert treffer is not None, "SUBNETZ= fehlt im Skript"
    return treffer.group(1)


def test_compose_gibt_dem_portal_netz_ein_festes_subnetz() -> None:
    compose = _compose()
    netz = compose["networks"]["bewerbung-portal-aus"]
    assert netz["ipam"]["config"] == [{"subnet": SUBNETZ}]
    assert "enable_ipv6" not in netz
    # Nur `portal` haengt an diesem Netz.
    haengen = [
        name
        for name, dienst in compose["services"].items()
        if "bewerbung-portal-aus" in (dienst.get("networks") or [])
    ]
    assert haengen == ["portal"]


def test_subnetz_im_skript_ist_das_der_compose_datei() -> None:
    netz = _compose()["networks"]["bewerbung-portal-aus"]
    assert _subnetz_im_skript() == netz["ipam"]["config"][0]["subnet"] == SUBNETZ


def test_unit_ruft_das_skript_beim_start_und_beim_stopp() -> None:
    zeilen = [z.strip() for z in UNIT.read_text(encoding="utf-8").splitlines()]
    for erwartet in (
        "After=docker.service",
        "Requires=docker.service",
        "Type=oneshot",
        "RemainAfterExit=yes",
        "ExecStart=/usr/local/sbin/bewerbung-portal-sperre add",
        "ExecStop=/usr/local/sbin/bewerbung-portal-sperre del",
        "WantedBy=multi-user.target",
    ):
        assert erwartet in zeilen, erwartet


def test_skript_ist_posix_sh_mit_strengem_modus() -> None:
    text = SKRIPT.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")
    assert "\nset -eu\n" in text
    assert b"\r" not in SKRIPT.read_bytes()
    # ip6tables steht nur im Kommentar: kein IPv6-Netz, Hinweis auf enable_ipv6.
    assert "ip6tables" in text
    assert not [
        z
        for z in text.splitlines()
        if "ip6tables" in z and not z.lstrip().startswith("#")
    ]


class _Umgebung:
    """Gemeinsamer Aufbau: falsches iptables im PATH, Regel-Speicher, Test-resolv.conf."""

    def __init__(self, tmp_path: Path, resolv: str) -> None:
        assert SHELL is not None
        self.shell = SHELL
        self.speicher = tmp_path / "regeln.txt"
        self.speicher.write_text("", encoding="utf-8", newline="\n")
        fake = tmp_path / "iptables"
        fake.write_text(FALSCHES_IPTABLES, encoding="utf-8", newline="\n")
        # Ohne Ausfuehrrecht scheitert das falsche Programm unter Linux mit Exit 126.
        fake.chmod(0o755)
        self.resolv = tmp_path / "resolv.conf"
        self.resolv.write_text(resolv, encoding="utf-8", newline="\n")
        self.env = {
            **os.environ,
            "PATH": f"{tmp_path.as_posix()}{os.pathsep}{os.environ['PATH']}",
            "FAKE_IPTABLES_SPEICHER": str(self.speicher),
            "PORTAL_SPERRE_RESOLV": str(self.resolv),
        }
        self.env.pop("IPTABLES", None)

    def lauf(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.shell, str(SKRIPT), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def regeln(self) -> list[str]:
        return self.speicher.read_text(encoding="utf-8").splitlines()

    def kette(self, name: str) -> list[str]:
        return [z[len(name) + 1 :] for z in self.regeln() if z.startswith(f"{name} ")]


RESOLV = "nameserver 100.100.100.100\nnameserver 127.0.0.53\nnameserver 8.8.8.8\n"


@pytest.fixture
def umgebung(tmp_path: Path) -> _Umgebung:
    return _Umgebung(tmp_path, RESOLV)


@braucht_shell
def test_skript_hat_gueltige_syntax() -> None:
    assert SHELL is not None
    pruefung = subprocess.run(
        [SHELL, "-n", str(SKRIPT)], capture_output=True, text=True
    )
    assert pruefung.returncode == 0, pruefung.stderr


@braucht_shell
def test_add_sperrt_jedes_ziel_in_docker_user_und_den_host_in_input(
    umgebung: _Umgebung,
) -> None:
    lauf = umgebung.lauf("add")
    assert lauf.returncode == 0, lauf.stderr
    docker_user = umgebung.kette("DOCKER-USER")
    for ziel in ZIELE:
        assert f"-s {SUBNETZ} -d {ziel} {REJECT}" in docker_user, ziel
    assert f"-s {SUBNETZ} {REJECT}" in umgebung.kette("INPUT")


@braucht_shell
def test_add_nimmt_nur_den_gesperrten_nameserver_aus(umgebung: _Umgebung) -> None:
    assert umgebung.lauf("add").returncode == 0
    docker_user = umgebung.kette("DOCKER-USER")
    eingang = umgebung.kette("INPUT")
    for proto in ("udp", "tcp"):
        assert (
            f"-s {SUBNETZ} -d 100.100.100.100 -p {proto} --dport 53 -j RETURN"
            in docker_user
        )
        assert (
            f"-s {SUBNETZ} -d 100.100.100.100 -p {proto} --dport 53 -j ACCEPT"
            in eingang
        )
    ausnahmen = [z for z in umgebung.regeln() if "--dport 53" in z]
    assert len(ausnahmen) == 4
    # 127.0.0.53 wird uebersprungen, 8.8.8.8 liegt ohnehin ausserhalb der Sperre.
    assert not [z for z in umgebung.regeln() if "127.0.0.53" in z or "8.8.8.8" in z]


@braucht_shell
def test_add_stellt_die_ausnahmen_vor_alle_reject_regeln(umgebung: _Umgebung) -> None:
    assert umgebung.lauf("add").returncode == 0
    for name, ausnahme in (("DOCKER-USER", "-j RETURN"), ("INPUT", "-j ACCEPT")):
        kette = umgebung.kette(name)
        indizes_ausnahme = [i for i, z in enumerate(kette) if z.endswith(ausnahme)]
        indizes_reject = [i for i, z in enumerate(kette) if "-j REJECT" in z]
        assert len(indizes_ausnahme) == 2, name
        assert indizes_reject, name
        assert max(indizes_ausnahme) < min(indizes_reject), name


@braucht_shell
def test_zweites_add_aendert_nichts(umgebung: _Umgebung) -> None:
    assert umgebung.lauf("add").returncode == 0
    nach_erstem = umgebung.regeln()
    assert len(nach_erstem) == len(ZIELE) + 1 + 4
    assert umgebung.lauf("add").returncode == 0
    assert umgebung.regeln() == nach_erstem


@braucht_shell
def test_del_entfernt_nur_die_eigenen_regeln(umgebung: _Umgebung) -> None:
    fremd = ["DOCKER-USER -j RETURN", "INPUT -i lo -j ACCEPT"]
    umgebung.speicher.write_text(
        "\n".join(fremd) + "\n", encoding="utf-8", newline="\n"
    )
    assert umgebung.lauf("add").returncode == 0
    assert len(umgebung.regeln()) > len(fremd)
    assert umgebung.lauf("del").returncode == 0
    assert umgebung.regeln() == fremd


@braucht_shell
def test_del_ohne_vorheriges_add_laeuft_sauber_durch(umgebung: _Umgebung) -> None:
    lauf = umgebung.lauf("del")
    assert lauf.returncode == 0, lauf.stderr
    assert umgebung.regeln() == []


@braucht_shell
def test_del_raeumt_auch_nach_geaendertem_nameserver_auf(umgebung: _Umgebung) -> None:
    assert umgebung.lauf("add").returncode == 0
    umgebung.resolv.write_text("nameserver 8.8.8.8\n", encoding="utf-8", newline="\n")
    assert umgebung.lauf("del").returncode == 0
    assert umgebung.regeln() == []


@braucht_shell
def test_zeigen_listet_nur_die_regeln_dieses_skripts(umgebung: _Umgebung) -> None:
    umgebung.speicher.write_text(
        "DOCKER-USER -j RETURN\n", encoding="utf-8", newline="\n"
    )
    assert umgebung.lauf("add").returncode == 0
    lauf = umgebung.lauf("zeigen")
    assert lauf.returncode == 0, lauf.stderr
    zeilen = lauf.stdout.splitlines()
    assert len(zeilen) == len(ZIELE) + 1 + 4
    assert all(SUBNETZ in z for z in zeilen)
    assert "-A DOCKER-USER -j RETURN" not in zeilen


@braucht_shell
def test_ohne_resolv_conf_gibt_es_keine_ausnahmen_und_keinen_fehler(
    umgebung: _Umgebung, tmp_path: Path
) -> None:
    umgebung.env["PORTAL_SPERRE_RESOLV"] = str(tmp_path / "gibt-es-nicht")
    assert umgebung.lauf("add").returncode == 0
    assert not [z for z in umgebung.regeln() if "--dport 53" in z]
    assert len(umgebung.regeln()) == len(ZIELE) + 1


@braucht_shell
@pytest.mark.parametrize("args", [(), ("anlegen",), ("add", "zusatz")])
def test_unbekannter_aufruf_endet_mit_exit_2_und_aendert_nichts(
    umgebung: _Umgebung, args: tuple[str, ...]
) -> None:
    lauf = umgebung.lauf(*args)
    assert lauf.returncode == 2
    assert lauf.stderr.strip()
    assert umgebung.regeln() == []


FREMD_IM_SUBNETZ = [
    "INPUT -s 10.231.42.0/24 -p tcp --dport 22 -j ACCEPT",
    "DOCKER-USER -s 10.231.42.0/24 -d 1.2.3.4 -j DROP",
    "DOCKER-USER ! -s 10.231.42.0/24 -d 10.0.0.0/8 -j REJECT --reject-with icmp-admin-prohibited",
    "INPUT -s 10.231.42.0/24 -p tcp --dport 53 -j RETURN",
    "DOCKER-USER -s 10.231.42.0/24 -d 8.8.8.8 -p udp --dport 53 -j ACCEPT",
    "DOCKER-USER -s 10.231.42.0/24 -d 10.0.0.0/8 -p tcp --dport 443 -j REJECT --reject-with icmp-admin-prohibited",
]


@braucht_shell
def test_fremde_regeln_im_subnetz_bleiben_bei_del_und_fehlen_in_zeigen(
    umgebung: _Umgebung,
) -> None:
    umgebung.speicher.write_text(
        "\n".join(FREMD_IM_SUBNETZ) + "\n", encoding="utf-8", newline="\n"
    )
    assert umgebung.lauf("add").returncode == 0
    zeigen = umgebung.lauf("zeigen")
    assert zeigen.returncode == 0, zeigen.stderr
    zeilen = zeigen.stdout.splitlines()
    assert len(zeilen) == len(ZIELE) + 1 + 4
    for fremd in FREMD_IM_SUBNETZ:
        kette, regel = fremd.split(" ", 1)
        assert f"-A {kette} {regel}" not in zeilen, fremd
    assert umgebung.lauf("del").returncode == 0
    assert umgebung.regeln() == FREMD_IM_SUBNETZ
    # Auch das Aufraeumen nach geaendertem Nameserver laesst Fremdes stehen.
    assert umgebung.lauf("add").returncode == 0
    umgebung.resolv.write_text("nameserver 8.8.8.8\n", encoding="utf-8", newline="\n")
    assert umgebung.lauf("del").returncode == 0
    assert umgebung.regeln() == FREMD_IM_SUBNETZ
