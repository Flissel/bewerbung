from __future__ import annotations

import subprocess
import sys

import pytest

_SPERRE = """
import importlib
import sys


class _Sperre:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"autogen_agentchat", "autogen_core", "autogen_ext", "openai"}:
            raise ImportError("gesperrt: " + name)
        return None


sys.meta_path.insert(0, _Sperre())
importlib.import_module(sys.argv[1])
print("ok")
"""


@pytest.mark.parametrize(
    "modul",
    [
        "bewerbung.control.runtime",
        "bewerbung.processing.publish",
        "bewerbung.processing.validation",
        "bewerbung.zentrale.werkstatt",
        "bewerbung.zentrale.betrieb",
    ],
)
def test_tick_pfad_braucht_kein_autogen(modul: str) -> None:
    """Bruch: der Tick-Container muesste AutoGen/OpenAI installieren, nur damit
    die Importe des Kontrollpfads gelingen."""
    ergebnis = subprocess.run(
        [sys.executable, "-I", "-c", _SPERRE, modul],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    assert ergebnis.stdout.strip() == "ok"
