from bewerbung.sources._html import extract_links, strip_html


def test_strip_html_removes_tags_and_keeps_words():
    assert strip_html("Build <strong>agents</strong>.") == "Build agents."


def test_strip_html_turns_line_breaks_into_newlines():
    assert strip_html("eins<br>zwei") == "eins\nzwei"


def test_strip_html_decodes_entities():
    assert strip_html("R&amp;D") == "R&D"


def test_strip_html_drops_script_and_style_content():
    assert strip_html("<style>a{}</style><script>x=1</script>Text") == "Text"


def test_extract_links_makes_relative_hrefs_absolute():
    html = '<a href="/jobs/1">Engineer</a>'
    assert extract_links(html, "https://acme.example/karriere") == [
        ("https://acme.example/jobs/1", "Engineer")
    ]


def test_extract_links_ignores_anchors_without_href():
    assert extract_links("<a>kein Link</a>", "https://acme.example") == []
