"""`formular_finden` in echtem Chromium: Weiterleitung eines Bewerbungslinks auf ein System.

Anzeige und Bewerbungslink kommen ueber `route`, alles Unbediente bricht ab. Chromium fragt bei
einer Weiterleitung nach `route.fulfill(status=302)` den Router nicht noch einmal, sondern geht
ins Netz. Darum loest `--host-resolver-rules` jeden Host ausser dem Ziel der Weiterleitung nicht
auf; dieses eine Ziel zeigt auf einen lokalen TLS-Server mit Wegwerf-Zertifikat. Echte Hosts werden
nie erreicht. Ohne Playwright, ohne `cryptography` oder ohne startbares Chromium wird uebersprungen,
mit Grund.
"""

from __future__ import annotations

import datetime
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright fehlt (Extra des Portal-Workers)")
pytest.importorskip("cryptography", reason="cryptography fehlt (Wegwerf-Zertifikat der Weiterleitung)")

from playwright.sync_api import sync_playwright  # noqa: E402

from bewerbung.portal.portale import Fundstelle, formular_finden  # noqa: E402
from chromium_hilfen import browser_pfade  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

ANZEIGE = "https://jobs.beispiel.de/stelle/42"
APPLY = ANZEIGE + "/apply"
ASHBY_HOST = "jobs.ashbyhq.com"
ASHBY_PFAD = "/beispiel/1234/application?utm_source=jobs.beispiel.de"
ASHBY = f"https://{ASHBY_HOST}{ASHBY_PFAD}"
APPLY_LINK = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'
ANZEIGE_HTML = f"<!doctype html><html><body><h1>Data Engineer</h1>{APPLY_LINK}</body></html>"
LEERE_APP = '<div id="root"></div>'


def _zertifikat(ordner: Path) -> tuple[Path, Path]:
    schluessel = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ASHBY_HOST)])
    jetzt = datetime.datetime.now(datetime.timezone.utc)
    zert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(schluessel.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(jetzt - datetime.timedelta(days=1))
        .not_valid_after(jetzt + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(ASHBY_HOST)]), critical=False)
        .sign(schluessel, hashes.SHA256())
    )
    cert_pfad, key_pfad = ordner / "cert.pem", ordner / "key.pem"
    cert_pfad.write_bytes(zert.public_bytes(serialization.Encoding.PEM))
    key_pfad.write_bytes(
        schluessel.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_pfad, key_pfad


@pytest.fixture(scope="module")
def ashby_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[int, list[str]]]:
    """Lokaler TLS-Server, der das Ziel der Weiterleitung spielt: eine Seite, die nichts rendert."""
    angefragt: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - Name vorgegeben
            angefragt.append(f"{self.headers.get('Host')}{self.path}")
            koerper = LEERE_APP.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(koerper)))
            self.end_headers()
            self.wfile.write(koerper)

        def log_message(self, *_a: Any) -> None:
            pass

    cert, key = _zertifikat(tmp_path_factory.mktemp("zert"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    kontext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    kontext.load_cert_chain(cert, key)
    server.socket = kontext.wrap_socket(server.socket, server_side=True)
    faden = threading.Thread(target=server.serve_forever, daemon=True)
    faden.start()
    yield server.server_address[1], angefragt
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def browser(ashby_server: tuple[int, list[str]]) -> Iterator[Any]:
    port = ashby_server[0]
    argumente = [f"--host-resolver-rules=MAP {ASHBY_HOST} 127.0.0.1:{port}, MAP * ~NOTFOUND"]
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True, args=argumente)
        except Exception as fehler:  # noqa: BLE001 - jeder Startfehler heisst: kein Browser
            grund = type(fehler).__name__
            b = None
            for pfad in browser_pfade():
                try:
                    b = p.chromium.launch(headless=True, executable_path=pfad, args=argumente)
                    break
                except Exception:  # noqa: BLE001, S112 - naechsten Build versuchen
                    continue
            if b is None:
                pytest.skip(f"Chromium fuer Playwright startet nicht ({grund}); "
                            "`uv run playwright install chromium`")
        yield b
        b.close()


@pytest.fixture
def seite(browser: Any) -> Iterator[tuple[Any, list[str]]]:
    kontext = browser.new_context(ignore_https_errors=True)
    angefragt: list[str] = []

    def bedienen(route: Any) -> None:
        url = route.request.url
        angefragt.append(url)
        if url == ANZEIGE:
            route.fulfill(status=200, content_type="text/html", body=ANZEIGE_HTML)
        elif url == APPLY:
            route.fulfill(status=302, headers={"location": ASHBY})
        else:
            route.abort()

    kontext.route("**/*", bedienen)
    yield kontext.new_page(), angefragt
    kontext.close()


def test_anzeige_mit_apply_302_auf_ashby(
    seite: tuple[Any, list[str]], ashby_server: tuple[int, list[str]]
) -> None:  # Abnahme §12
    page, angefragt = seite
    page.goto(ANZEIGE)
    assert formular_finden(page, ANZEIGE, laden_ms=5_000) == Fundstelle(None, ASHBY, "system")
    assert angefragt == [ANZEIGE, APPLY]  # das Ziel der Weiterleitung ging nicht ueber den Router
    assert ashby_server[1] == [f"{ASHBY_HOST}{ASHBY_PFAD}"]
