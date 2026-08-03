from datetime import datetime, timezone

import httpx

from bewerbung.sources import inbox

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def test_parse_lines_reads_the_pipe_format():
    lines = ["https://x.example/1 | Acme GmbH | Backend Dev"]
    assert inbox.parse_lines(lines) == [("https://x.example/1", "Acme GmbH", "Backend Dev")]


def test_parse_lines_skips_comments_and_blank_lines():
    lines = ["# Notiz", "", "   ", "https://x.example/1 | A | B"]
    assert len(inbox.parse_lines(lines)) == 1


def test_parse_lines_ignores_lines_without_all_three_fields():
    assert inbox.parse_lines(["https://x.example/1 | Acme"]) == []


def test_parse_lines_skips_prose_lines_that_are_not_urls_even_with_two_pipes():
    # Regression: die Formaterklaerung in inbox.md ("Eine Zeile je Stelle,
    # Format: URL | Firma | Rolle") enthaelt selbst zwei Pipe-Zeichen und
    # wurde faelschlich als echter Eintrag geparst, weil nur die Feldzahl
    # geprueft wurde, nicht ob das erste Feld ueberhaupt eine URL ist.
    lines = ["Eine Zeile je Stelle, Format: URL | Firma | Rolle"]
    assert inbox.parse_lines(lines) == []


def test_fetch_downloads_the_page_text_for_each_entry(tmp_path):
    path = tmp_path / "inbox.md"
    path.write_text("https://x.example/1 | Acme | Dev\n", encoding="utf-8")
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<p>Wir suchen Dich</p>"))
    )
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 1
    assert jobs[0].company == "Acme"
    assert jobs[0].title == "Dev"
    assert jobs[0].description == "Wir suchen Dich"
    assert jobs[0].source == "inbox"


def test_fetch_keeps_the_entry_even_when_the_page_cannot_be_loaded(tmp_path):
    path = tmp_path / "inbox.md"
    path.write_text("https://x.example/1 | Acme | Dev\n", encoding="utf-8")
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(403, text="<p>Zugriff verweigert. Bitte melden Sie sich an.</p>")
        )
    )
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 1
    assert jobs[0].description == ""
    assert "Zugriff verweigert" not in jobs[0].description


def test_fetch_keeps_every_entry_even_when_a_request_raises_a_connect_error(tmp_path):
    path = tmp_path / "inbox.md"
    path.write_text(
        "https://x.example/1 | Acme | Dev\n"
        "https://x.example/2 | Beta | QA\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/1":
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, text="<p>Wir suchen Dich</p>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 2
    assert jobs[0].description == ""
    assert jobs[1].description == "Wir suchen Dich"


def test_fetch_returns_nothing_when_the_file_is_absent(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="x")))
    assert inbox.fetch(client, {"path": str(tmp_path / "fehlt.md")}, NOW) == []
