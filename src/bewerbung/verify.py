from __future__ import annotations

import re
from dataclasses import dataclass

# Zahlen enden an der letzten Ziffer, nicht an einer Wortgrenze: "10x",
# "40h", "100GB", "42Agenten" und Zahlen mit mehr als sechs Stellen sind
# Behauptungen (M3 Task 4, Fix-Runde 1). Mit "\b" am Ende blieben sie
# unsichtbar - auf beiden Seiten, weil Korpus und Pruefung dieselbe Funktion
# nutzen. Dasselbe fuer Jahreszahlen ("2048GB" ist eine Jahr-Behauptung,
# keine stille Luecke zwischen _YEAR und _NUMBER).
_YEAR = re.compile(r"\b(?:19|20)\d{2}(?!\d)")
_NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?(?!\d)")
_TERM = re.compile(r"\b[A-ZÄÖÜ][A-Za-zÄÖÜäöüß0-9_.+#-]{2,}\b")
# Deutsches Datum TT.MM.JJJJ. Der Tag-Monat-Teil ("13.09") ist keine
# pruefbare Zahlenbehauptung - er steht nie im Corpus, weil das Profil Daten
# als JJJJ-MM fuehrt. Nur die Jahreszahl darin bleibt eine Behauptung (wird
# separat ueber _YEAR erfasst).
#
# Tag und Monat sind auf gueltige Kalenderwerte eingeengt (1-31 bzw. 1-12).
# Ohne diese Einengung wuerde JEDE zweistellige Ziffernfolge vor einer
# belegten Jahreszahl als "Datum" durchgehen und damit von der Zahlenpruefung
# ausgenommen - ein Fix, der Fehlalarme reduziert, darf keinen Weg schaffen,
# auf dem eine erfundene Zahl unsichtbar wird ("42.99.1996" muss "42.99"
# weiter als unbelegte Zahl melden).
_DATE = re.compile(r"\b(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:19|20)\d{2}\b")
# ISO-Datum JJJJ-MM(-TT) und Uhrzeit HH:MM, gleiche Regel wie beim deutschen
# Datum: Monat, Tag, Stunde und Minute sind keine Zahlenbehauptungen, die
# Jahreszahl bleibt eine (M1-Ruling, umgesetzt in M3 Task 4). Ohne das zog
# korpus_aus_werten die "12" aus "2025-12" in den Korpus, und die belegte
# dann ein erfundenes "12 Jahre Erfahrung". Wie bei _DATE nur gueltige
# Kalender- und Uhrzeitwerte, damit "2025-13" oder "25:61" sichtbar bleiben.
_ISO_DATE = re.compile(r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?\b")
_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
# Monat/Jahr ("seit 06/2024"): der Monat ist keine Zahlenbehauptung, die
# Jahreszahl bleibt eine. Nur gueltige Monate, "13/2024" bleibt sichtbar.
_MONAT_JAHR = re.compile(r"\b(?:0?[1-9]|1[0-2])/(?:19|20)\d{2}\b")
# Das Wort hinter einer Zahl: uebersprungen wird Leerraum ohne
# Zeilenumbruch und jedes Zeichen, das weder Wortzeichen noch Satzzeichen
# (.,;:!?) ist - Striche, Klammern, Anfuehrungszeichen, Markup ("*", "|"),
# Schraegstrich, Plus, Prozent ("20 — Spaces", "20 (Jahre)", "**7** Tools",
# "| 9 | Repos |"). Satzzeichen, Zeilenumbruch und Ziffern beenden den
# Kontext; dann gibt es kein Folgewort (Fix-Runde 1, I1).
_FOLGEWORT = re.compile(r"(?:[^\S\r\n]|[^\w\s.,;:!?])*([^\W\d_]+)")
_STAMM_LAENGE = 5

# Groß geschriebene Wörter ohne Faktengehalt: Anrede, Grußformel, Pronomen,
# Satzanfänge, Bewerbungsvokabular. Alles andere in Großschreibung gilt als
# überprüfbare Behauptung.
#
# Bewusst KEINE Ausnahme für "erstes Wort im Satz": eine solche Regel liesse
# jeden erfundenen Begriff durch, sobald er einen Satz eröffnet
# ("Kubernetes betreibe ich täglich."). Lieber ein paar Füllwörter mehr in
# dieser Liste als ein Loch in der Prüfung.
_STOPWORDS = {
    word.casefold()
    for word in (
        # Anrede und Grußformel (inkl. gaengige Varianten: "Liebes Team",
        # "Freundliche/Herzliche/Beste/Viele Grüße" neben "mit freundlichen
        # Grüßen" - Fund aus Fix-Runde 1, zweiter Durchgang)
        "Sehr", "geehrte", "geehrter", "Damen", "Herren", "Grüßen", "Grüße",
        "freundlichen", "Freundliche", "Herzliche", "Beste", "Viele",
        "Hallo", "Guten", "Tag", "Liebes", "Liebe",
        # Pronomen und Artikel (inkl. weitere Flexionsformen: "Mein" Nominativ
        # neben "meine"/"meinen"/"meiner", "Ihrem"/"Ihres" neben den bereits
        # vorhandenen Formen von "Ihr" - Fund aus Fix-Runde 1, zweiter Durchgang)
        "Ich", "mir", "mich", "meine", "meinen", "meiner", "Mein", "Meinem", "Meines",
        "Sie", "Ihre", "Ihren", "Ihrer", "Ihr", "Ihnen", "Ihrem", "Ihres",
        "der", "die", "das", "den", "dem", "Wir", "uns",
        # Monatsnamen (nie eine pruefbare Behauptung, aber haeufig in
        # Datumsangaben mit Textform: "seit Juni 2024")
        "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
        "September", "Oktober", "November", "Dezember",
        # Häufige Satzanfänge und Füllwörter
        "als", "bei", "bis", "von", "vom", "aus", "über", "durch", "für", "mit",
        "und", "oder", "auch", "Seit", "nach", "vor", "gerne", "dabei", "Deshalb",
        "daher", "darum", "damit", "dann", "dort", "hier", "heute", "besonders",
        "genau", "gerade", "zudem", "außerdem", "weil", "wenn", "was", "wie", "wo",
        "in", "im", "an", "am", "auf", "zu", "zum", "zur", "es", "ein", "eine",
        # Weitere Satzeinleitungen, Adverbien und Konnektoren ohne Faktengehalt
        # (Fund aus Fix-Runde 1: Reviewer-Fehlalarme waren fast ausschliesslich
        # grossgeschriebene Satzanfaenge dieser Art).
        "Zuvor", "Davor", "Bereits", "Anschließend", "Aktuell", "Fachlich",
        "Insgesamt", "Kurz", "Technisch", "Ebenso", "Persönlich", "Ferner",
        "Weiterhin", "Zusätzlich", "Schließlich", "Abschließend", "Insbesondere",
        "Grundsätzlich", "Prinzipiell", "Zusammenfassend", "Bislang", "Bisher",
        "Mittlerweile", "Inzwischen", "Nebenbei", "Ansonsten", "Trotzdem",
        "Dennoch", "Allerdings", "Jedoch", "Sowohl", "Stattdessen", "Folglich",
        "Somit", "Demnach", "Diesbezüglich", "Konkret", "Beruflich", "Privat",
        "Parallel", "Regelmäßig", "Selbstständig", "Eigenständig", "Zunächst",
        "Zuletzt", "Jahr", "Jahre", "Jahren",
        # Bewerbungsvokabular ohne Faktengehalt
        "Bewerbung", "Stelle", "Position", "Rolle", "Team", "Unternehmen", "Firma",
        "Aufgaben", "Erfahrung", "Kenntnisse", "Interesse", "freue",
    )
}


def ist_stoppwort(wort: str) -> bool:
    """Oeffentliche Sicht auf die Stoppwortliste — die Pflichtpruefung
    (bewerbung.pruefung) braucht sie fuer Bindestrich-Komposita."""
    return wort.casefold() in _STOPWORDS


@dataclass(frozen=True)
class Claim:
    text: str
    kind: str


def extract_claims(text: str) -> list[Claim]:
    claims: list[Claim] = []
    seen: set[tuple[str, str]] = set()

    def add(value: str, kind: str) -> None:
        key = (value.casefold(), kind)
        if key not in seen:
            seen.add(key)
            claims.append(Claim(value, kind))

    for match in _YEAR.finditer(text):
        add(match.group(0), "jahr")
    for match in _zahl_treffer(text):
        add(match.group(0), "zahl")
    for match in _TERM.finditer(text):
        value = match.group(0)
        if value.casefold() not in _STOPWORDS:
            add(value, "begriff")
    return claims


def _zahl_treffer(text: str) -> list[re.Match[str]]:
    """Jede Fundstelle einer Zahl der Art "zahl" — ohne Jahreszahlen und ohne
    Ziffern innerhalb eines deutschen Datums, eines ISO-Datums, einer
    Monat/Jahr-Angabe oder einer Uhrzeit. extract_claims und
    zahlen_mit_folgewort lesen beide hieraus, damit sie dieselben Zahlen sehen."""
    date_spans = [
        match.span()
        for pattern in (_DATE, _ISO_DATE, _MONAT_JAHR, _TIME)
        for match in pattern.finditer(text)
    ]

    def _inside_a_date(start: int, end: int) -> bool:
        return any(date_start <= start and end <= date_end for date_start, date_end in date_spans)

    return [
        match
        for match in _NUMBER.finditer(text)
        if not _YEAR.fullmatch(match.group(0)) and not _inside_a_date(match.start(), match.end())
    ]


def zahlen_mit_folgewort(text: str) -> list[tuple[str, str | None]]:
    """Jede Fundstelle einer "zahl"-Behauptung (in Textreihenfolge, ohne
    Zusammenfassen) mit dem Wort direkt dahinter, so wie es im Text steht.
    None, wenn kein Wort folgt (Satzzeichen, Zeilenende, Ziffer), siehe
    _FOLGEWORT."""
    paare: list[tuple[str, str | None]] = []
    for match in _zahl_treffer(text):
        folgewort = _FOLGEWORT.match(text, match.end())
        paare.append((match.group(0), folgewort.group(1) if folgewort else None))
    return paare


def wortstamm(wort: str) -> str:
    """Die ersten fuenf Buchstaben, casefold — "Agenten" und "Agent" teilen
    den Stamm "agent"."""
    return wort.casefold()[:_STAMM_LAENGE]


def zahlen_mit_kontext(text: str) -> list[tuple[str, str | None]]:
    """zahlen_mit_folgewort mit dem Wortstamm statt des Worts ("42 Agenten" ->
    ("42", "agent")). Grundlage der Zahl+Folgewort-Regel der Pflichtpruefung —
    auf der Entwurfsseite (bewerbung.pruefung) wie auf der Profilseite
    (fakten.zahl_kontexte)."""
    return [
        (zahl, wortstamm(wort) if wort is not None else None)
        for zahl, wort in zahlen_mit_folgewort(text)
    ]


def _is_covered(value: str, allowed: set[str]) -> bool:
    """Ein Begriff gilt als belegt, wenn er selbst im erlaubten Vokabular steht.
    Bei einem Bindestrich-Kompositum (z.B. "Python-Kenntnisse", "BMW-Ausbildung")
    gilt das auch dann, wenn jedes einzelne Segment entweder belegt oder ein
    Stoppwort ist - deutsches Bewerbungsdeutsch haengt Fakten routinemaessig in
    Komposita ein, das ist der Normalfall, keine Randform.

    Die Gesamtform wird zuerst direkt geprueft: ein Fachbegriff, der selbst mit
    Bindestrich im Corpus steht (z.B. ein Skill wie "MCP-Server" oder
    "Multi-Agent-Systeme"), darf nicht durch ein zufaellig unbelegtes Segment
    auseinandergerissen werden. Erst wenn die Gesamtform nicht direkt belegt
    ist, wird segmentweise geprueft - und dort reicht ein einziges Segment,
    das weder belegt noch Stoppwort ist, um das ganze Kompositum als nicht
    belegt zu melden ("Kubernetes-Cluster" bleibt eine Fundstelle, weil
    "Kubernetes" nirgends belegt ist)."""
    if value.casefold() in allowed:
        return True
    if "-" not in value:
        return False
    segments = [segment for segment in value.split("-") if segment]
    if not segments:
        return False
    return all(segment.casefold() in allowed or segment.casefold() in _STOPWORDS for segment in segments)


def uncovered(text: str, corpus: set[str], extra_allowed: set[str]) -> list[Claim]:
    """Gibt die Behauptungen zurück, für die es keinen Beleg gibt.
    `extra_allowed` enthält die Begriffe aus der Stellenanzeige — die darf das
    Anschreiben aufgreifen, ohne dass sie im Master-Profil stehen."""
    allowed = {value.casefold() for value in corpus} | {value.casefold() for value in extra_allowed}
    return [claim for claim in extract_claims(text) if not _is_covered(claim.text, allowed)]
