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
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 1
    assert jobs[0].description == ""


def test_fetch_returns_nothing_when_the_file_is_absent(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="x")))
    assert inbox.fetch(client, {"path": str(tmp_path / "fehlt.md")}, NOW) == []
