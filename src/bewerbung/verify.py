from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache

# Zahlen enden an der letzten Ziffer, nicht an einer Wortgrenze: "10x",
# "40h", "100GB", "42Agenten" und Zahlen mit mehr als sechs Stellen sind
# Behauptungen (M3 Task 4, Fix-Runde 1). Mit "\b" am Ende blieben sie
# unsichtbar - auf beiden Seiten, weil Korpus und Pruefung dieselbe Funktion
# nutzen. Dasselbe fuer Jahreszahlen ("2048GB" ist eine Behauptung, keine
# stille Luecke zwischen _YEAR und _NUMBER; ob "jahr" oder "zahl", siehe
# _jahr_ist_anzahl).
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


# Ausgeschriebene Zahlen sind Behauptungen wie Ziffern: "zwoelf Jahre" belegt
# "12 Jahre" und umgekehrt (A2.1 Task 2). Eine feste Wortliste liess "fuenfzehn",
# "fuenfundzwanzig", "zweihundert" oder "zwoelfjaehrige" durch, deshalb liest
# zahlwort_wert deutsche Kardinalzahlen von 2 bis 999999 (Fix-Runde 1, Final-Review F2):
#   Einer      zwei ... neun ("ein" nur innerhalb einer Zusammensetzung)
#   10 bis 19  zehn, elf, zwoelf, dreizehn ... neunzehn
#   Zehner     zwanzig ... neunzig; Einer + "und" + Zehner (einundzwanzig)
#   Hunderter  [Einer]hundert (zweihundert); "hundert" allein ist 100
#   Tausender  [Faktor]tausend, der Faktor ist jede Zahl von 1 bis 999 (dreitausend,
#              zehntausend, zweihundertfuenfzigtausend, tausendfuenfhundert);
#              "tausend" allein ist 1000
#   dazu       "dutzend" = 12, "hunderte(n)" = 100, "tausende(n)" = 1000
# Million und Milliarde sind Mengenwoerter, keine Kardinalzahlen dieser Funktion:
# zahlwoerter_als_ziffern liest sie mit der Zahl davor ("zwei Millionen" = 2000000,
# "eine Million" = 1000000, "1,5 Mio." = 1500000).
# Kein Zahlwort: "ein", "eine", "einen", "eins" allein (Artikel, kein
# Zahlenanspruch: "ein Projekt"), Ordnungszahlen ("im zweiten Jahr"), alles ueber
# 999999 und jedes Wort, das sich nicht ganz so lesen laesst.
_EINER = {
    "zwei": 2, "drei": 3, "vier": 4, "fuenf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9,
}  # fmt: skip
_ZEHN_BIS_NEUNZEHN = {
    "zehn": 10, "elf": 11, "zwoelf": 12, "dreizehn": 13, "vierzehn": 14, "fuenfzehn": 15,
    "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19,
}  # fmt: skip
_ZEHNER = {
    "zwanzig": 20, "dreissig": 30, "vierzig": 40, "fuenfzig": 50, "sechzig": 60,
    "siebzig": 70, "achtzig": 80, "neunzig": 90,
}  # fmt: skip
_VAGE_PLURALE = {"hunderte": 100, "hunderten": 100, "tausende": 1000, "tausenden": 1000}
# Endungen, die direkt hinter einer Zahl stehen koennen ("zwoelfjaehrige",
# "zehnfach", "dreimal", "fuenfkoepfig", "dreimonatig"): nur die Zahl wird zur Ziffer,
# die Endung bleibt als Folgewort der Zahl+Folgewort-Regel stehen ("12jaehrige" ->
# Folgewort "jaehrige"). Verglichen wird nach der ae/oe/ue-Faltung (_gefaltet), und
# nur diese Liste zaehlt: "Zweifel", "Dreieck", "Vierteljahr", "Zweitsprache",
# "einmal" oder "einsprachig" sind keine Zahl mit Endung.
_ZAHL_ENDUNGEN = (
    "jaehr", "jahres", "fach", "mal", "monat", "woech", "taeg", "stuend", "minuet", "koepf",
    "stellig", "sprach", "prozent", "teilig", "seitig",
)  # fmt: skip
_ZAHLWORT_MAX_LAENGE = 64
_WORT = re.compile(r"\b[^\W\d_]+\b")
# Million und Milliarde (auch "Mio."/"Mrd."), mit der Zahl davor, wenn eine davorsteht: eine
# Ziffernfolge ("2", "1,5"), ein Zahlwort ("zwei") oder ein Artikel ("eine Million"). Das Wort
# davor wird mit erfasst, ob es eine Zahl ist oder nicht; die Auswertung (_menge_lesen) entscheidet.
# "Millionaer" und "Millionenprojekt" sind keine Mengenwoerter (kein Wortzeichen dahinter),
# "Euromillion" und "2Millionen" auch nicht (keins davor).
_MENGE = re.compile(
    r"(?:(?<![\w.,])(?P<faktor>\d+(?:,\d+)?|[^\W\d_]+)(?P<luecke>[^\S\r\n]+))?"
    r"(?<!\w)(?P<wort>Million(?:en)?|Milliarde(?:n)?|(?:Mio|Mrd)\.?)(?!\w)",
    re.IGNORECASE,
)
_MENGEN = {"million": 10**6, "millionen": 10**6, "milliarde": 10**9, "milliarden": 10**9}
_MENGEN_ABKUERZUNGEN = {"mio": 10**6, "mrd": 10**9}
_MENGEN_ARTIKEL = frozenset({"ein", "eine", "einer", "einem", "einen", "eines"})
_ZIFFERN_FAKTOR = re.compile(r"\d+(?:,\d+)?")
# Eine Ziffernfolge von mehr Zeichen wird nicht multipliziert (int() liest nur begrenzt viele Ziffern).
_FAKTOR_MAX_LAENGE = 15


def _gefaltet(wort: str) -> str:
    """NFC, casefold (ß -> ss) und die Umschrift ae/oe/ue fuer ä/ö/ü: "Fünf" und
    "fuenf", "Dreißig" und "dreissig" sind dasselbe Wort."""
    gefaltet = unicodedata.normalize("NFC", wort).casefold()
    return gefaltet.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")


def _faktor(teil: str) -> int | None:
    """Der Faktor vor "hundert": nichts oder "ein" ist 1, sonst zwei ... neun."""
    return 1 if teil in ("", "ein") else _EINER.get(teil)


def _unter_hundert(teil: str, nach_hunderter: bool) -> int | None:
    """Der Rest einer Zahl unter 100. "ein" und "eins" zaehlen nur hinter einem
    Hunderter oder Tausender ("hunderteins"), nie allein."""
    if teil in _ZEHN_BIS_NEUNZEHN:
        return _ZEHN_BIS_NEUNZEHN[teil]
    if teil in _ZEHNER:
        return _ZEHNER[teil]
    if teil in _EINER:
        return _EINER[teil]
    if nach_hunderter and teil in ("ein", "eins"):
        return 1
    einer, und, zehner = teil.partition("und")
    if und and zehner in _ZEHNER and (einer == "ein" or einer in _EINER):
        return (1 if einer == "ein" else _EINER[einer]) + _ZEHNER[zehner]
    return None


def _unter_tausend(teil: str, nach_hoeherem: bool) -> int | None:
    """Der Wert eines Wortteils unter 1000 ("zwanzig", "hundertundzwanzig",
    "zweihundertfuenfzig"). `nach_hoeherem`: der Teil folgt auf einen Tausender; dann
    zaehlt auch "ein"/"eins" als Rest ("tausendeins"), allein nie."""
    davor, trenner, rest = teil.partition("hundert")
    if not trenner:
        return _unter_hundert(teil, nach_hunderter=nach_hoeherem)
    faktor = _faktor(davor)
    if faktor is None:
        return None
    summe = faktor * 100
    if rest == "":
        return summe
    if rest.startswith("und"):  # "hundertundzwanzig"
        rest = rest[3:]
    einer_zehner = _unter_hundert(rest, nach_hunderter=True)
    return None if einer_zehner is None else summe + einer_zehner


def zahlwort_wert(wort: str) -> int | None:
    """Der Wert eines deutschen Kardinalzahlworts (2 bis 999999, "dutzend" = 12,
    "hunderte(n)" = 100, "tausende(n)" = 1000), ohne Gross-/Kleinschreibung und
    mit ä/ö/ü/ß oder ae/oe/ue/ss; None, wenn das Wort kein solches Zahlwort ist
    (Artikel "ein"/"eine"/"eins", Ordnungszahlen, Zahlen ueber 999999, Million
    und Milliarde, Ableitungen, jede andere Zeichenfolge). Der Faktor vor
    "tausend" ist jede Zahl von 1 bis 999 ("zehntausend", "dreihunderttausend").
    Wirft nie."""
    gefaltet = _gefaltet(wort)
    if gefaltet == "dutzend":
        return 12
    if gefaltet in _VAGE_PLURALE:
        return _VAGE_PLURALE[gefaltet]
    davor, trenner, danach = gefaltet.partition("tausend")
    if not trenner:
        return _unter_tausend(gefaltet, nach_hoeherem=False)
    faktor = 1 if davor in ("", "ein") else _unter_tausend(davor, nach_hoeherem=False)
    if faktor is None:
        return None
    summe = faktor * 1000
    if danach == "":
        return summe
    if danach.startswith("und"):  # "tausendundeins"
        rest = _unter_hundert(danach[3:], nach_hunderter=True)
    else:
        rest = _unter_tausend(danach, nach_hoeherem=True)
    return None if rest is None else summe + rest


@lru_cache(maxsize=8192)
def _wort_zahl(wort: str) -> tuple[int, str] | None:
    """(Wert, Endung), wenn `wort` ein Zahlwort ist (Endung "") oder ein Zahlwort mit einer
    Endung aus _ZAHL_ENDUNGEN ("zwoelfjaehrige" -> (12, "jaehrige")); sonst None."""
    if len(wort) > _ZAHLWORT_MAX_LAENGE:
        return None
    wert = zahlwort_wert(wort)
    if wert is not None:
        return wert, ""
    for ende in range(3, len(wort)):
        if _gefaltet(wort[ende:]).startswith(_ZAHL_ENDUNGEN):
            wert = zahlwort_wert(wort[:ende])
            if wert is not None:
                return wert, wort[ende:]
    return None


def _faktor_wert(faktor: str) -> Decimal | None:
    """Der Wert des Worts vor einem Mengenwort: Ziffern ("2", "1,5"), ein Artikel
    ("eine" Million) oder ein Zahlwort ("zwanzig"); None, wenn es keins davon ist."""
    if _ZIFFERN_FAKTOR.fullmatch(faktor):
        if len(faktor) > _FAKTOR_MAX_LAENGE:
            return None
        try:
            return Decimal(faktor.replace(",", "."))
        except InvalidOperation:
            return None
    if faktor.casefold() in _MENGEN_ARTIKEL:
        return Decimal(1)
    if len(faktor) > _ZAHLWORT_MAX_LAENGE:
        return None
    wert = zahlwort_wert(faktor)
    return None if wert is None else Decimal(wert)


def _menge_lesen(treffer: re.Match[str]) -> tuple[str, str, str] | None:
    """Was ein Treffer von _MENGE wird: (Ersatztext, Ziffern, so geschrieben); None, wenn der
    Treffer bleibt, wie er ist.

    Steht eine Zahl davor (Ziffern, Zahlwort, Artikel "eine"), wird multipliziert: "zwei
    Millionen", "2 Millionen" und "2 Mio." sind 2000000, "eine Million" 1000000, "1,5
    Milliarden" 1500000000. Sonst ("Millionen von Nutzern", "2.5 Millionen": ein Punkt
    kann Tausender- oder Dezimaltrenner sein) ist das Mengenwort selbst die Behauptung
    (1000000 bzw. 1000000000), und was davor steht, bleibt. Die Abkuerzungen "Mio" und
    "Mrd" sind ohne lesbare Zahl davor kein Mengenwort."""
    kern = treffer.group("wort").casefold().rstrip(".")
    abkuerzung = kern in _MENGEN_ABKUERZUNGEN
    menge = _MENGEN_ABKUERZUNGEN.get(kern) if abkuerzung else _MENGEN.get(kern)
    if menge is None:  # ein Wort, das nur unter Unicode-Regeln wie "Million" aussieht
        return None
    faktor = treffer.group("faktor")
    wert = None if faktor is None else _faktor_wert(faktor)
    if wert is not None:
        produkt = wert * menge
        if produkt == produkt.to_integral_value():
            ziffern = str(int(produkt))
            return ziffern, ziffern, treffer.group(0)
    if abkuerzung:
        return None
    davor = treffer.group(0)[: treffer.start("wort") - treffer.start()]
    return davor + str(menge), str(menge), treffer.group("wort")


def _uebersetzen(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Der Text in NFC mit Ziffern statt Zahlwoertern, dazu jede Ersetzung als (Ziffern, so
    geschrieben, wie im Text). Erst die Mengenwoerter (Million, Milliarde), dann die
    Zahlwoerter."""
    ersetzt: list[tuple[str, str]] = []

    def menge(treffer: re.Match[str]) -> str:
        lesung = _menge_lesen(treffer)
        if lesung is None:
            return treffer.group(0)
        ersatz, ziffern, geschrieben = lesung
        ersetzt.append((ziffern, geschrieben))
        return ersatz

    def zahlwort(treffer: re.Match[str]) -> str:
        original = treffer.group(0)
        lesung = _wort_zahl(original)
        if lesung is None:
            return original
        wert, endung = lesung
        ersetzt.append((str(wert), original))
        return str(wert) + endung

    gelesen = _MENGE.sub(menge, unicodedata.normalize("NFC", text))
    return _WORT.sub(zahlwort, gelesen), ersetzt


def zahlwoerter_als_ziffern(text: str) -> str:
    """Ersetzt jedes Zahlwort (zahlwort_wert) durch seine Ziffern ("Zwölf Jahre"
    -> "12 Jahre", "fünfundzwanzig Kunden" -> "25 Kunden", "ein Dutzend
    Projekte" -> "ein 12 Projekte") und, steht direkt dahinter eine Endung wie
    "jähr...", "fach", "mal", "monat...", "köpf..." (_ZAHL_ENDUNGEN), nur die Zahl
    davor ("zwölfjährige" -> "12jährige", "dreimal" -> "3mal", "dreimonatiges" ->
    "3monatiges"). Million und Milliarde (auch "Mio."/"Mrd.") werden mit der Zahl
    davor zu Ziffern ("zwei Millionen" -> "2000000", "eine Million" -> "1000000",
    "1,5 Mio." -> "1500000"), siehe _menge_lesen. Der übrige Text bleibt
    unverändert, aber in NFC. Ein Bindestrich ist eine Wortgrenze, wie bei Ziffern
    ("Drei-Tage-Woche" -> "3-Tage-Woche"). Ein Wort, das sich nicht lesen lässt,
    bleibt stehen.

    extract_claims und zahlen_mit_folgewort rufen das zuerst auf — fuer den
    Entwurf wie fuer das Profil (profil.korpus_aus_werten und
    fakten.zahl_kontexte_aus_werten lesen ueber dieselben Funktionen)."""
    return _uebersetzen(text)[0]


def zahlwoerter_wie_geschrieben(text: str) -> dict[str, tuple[str, ...]]:
    """Zu jeder Zahl, die zahlwoerter_als_ziffern aus einem Wort gemacht hat, die Woerter, wie
    der Text sie schreibt: {"12": ("Zwölf", "Dutzend"), "3": ("dreimonatiges",),
    "2000000": ("zwei Millionen",)}. Bei einer Endung steht das ganze Wort da. Jede
    Schreibung kommt einmal vor (Gross-/Kleinschreibung egal), in Textreihenfolge. Zahlen,
    die der Text als Ziffern schreibt, fehlen. Nur eine Auskunft fuer Meldungen: die Pruefung
    selbst liest die Ziffern."""
    gesammelt: dict[str, list[str]] = {}
    for ziffern, geschrieben in _uebersetzen(text)[1]:
        woerter = gesammelt.setdefault(ziffern, [])
        if geschrieben.casefold() not in {wort.casefold() for wort in woerter}:
            woerter.append(geschrieben)
    return {ziffern: tuple(woerter) for ziffern, woerter in gesammelt.items()}


def sieht_aus_wie_jahr(zahl: str) -> bool:
    """True, wenn `zahl` ganz aus einer vierstelligen Jahreszahl (1900 bis 2099) besteht —
    ob sie als Jahr oder als Anzahl gelesen wird, sagt _jahr_ist_anzahl."""
    return _YEAR.fullmatch(zahl) is not None


# Jahreszahl oder Anzahl? "2025 Tests" ist eine Anzahl, die zufaellig wie ein
# Jahr aussieht; liess man sie als Jahr durch, belegte jede Jahreszahl im
# Profil sie. Eine Jahreszahl bleibt "jahr" (A2.1 Task 2), wenn mindestens
# eins gilt:
#   1. das Wort direkt davor (gleiche Zeile) ist ein Jahreswort oder Monatsname,
#   2. sie steht in einem Zeitraum mit einer zweiten Jahreszahl ("2021–2023",
#      "2021-2023", "2021 bis 2023", "zwischen 2019 und 2021"),
#   3. ihr folgt kein Wort,
#   4. ihr Folgewort ist ein Funktionswort ("2019 bei BMW", "2021 und 2023").
# Funktionswoerter sind Praepositionen, Konjunktionen, Artikel und Pronomen
# (_FUNKTIONSWOERTER), nicht jedes Stoppwort: "Unternehmen", "Team", "Aufgaben",
# "Kenntnisse" oder "Jahre" stehen auf der Stoppliste, weil sie als Begriff nichts
# behaupten, sind aber Hauptwoerter - "Fuer 2000 Unternehmen" ist eine Anzahl.
# Sonst ist sie eine Anzahl ("zahl", mit Folgewort). Die Regel raet nicht:
# "2019 begann ich" gilt als Anzahl, geschrieben wird "Im Jahr 2019 ...".
_JAHRES_VORWOERTER = frozenset(
    {
        "seit", "im", "in", "ab", "bis", "von", "vom", "zwischen", "jahr", "jahre", "jahren",
        "jahres", "anfang", "ende", "mitte", "frühjahr", "fruehjahr", "sommer", "herbst", "winter",
        "januar", "februar", "märz", "maerz", "april", "mai", "juni", "juli", "august",
        "september", "oktober", "november", "dezember",
    }
)  # fmt: skip
# Regel 4: das Folgewort einer Jahreszahl, das sie zur Jahresangabe macht. Verglichen wird nach
# der ae/oe/ue-Faltung ("für" und "fuer"). Bewusst klein: nur Funktionswoerter, keine Hauptwoerter
# und keine Adverbien ("2019 dann ..." ist eine Anzahl, die Regel raet nicht).
_FUNKTIONSWOERTER = frozenset(
    _gefaltet(wort)
    for wort in (
        # Praepositionen
        "an", "am", "auf", "aus", "bei", "bis", "durch", "für", "im", "in", "mit", "nach", "über",
        "von", "vom", "vor", "zu", "zum", "zur",
        # Konjunktionen
        "als", "und", "oder", "weil", "wenn", "wie", "was", "wo", "damit",
        # Artikel
        "der", "die", "das", "den", "dem", "ein", "eine",
        # Pronomen
        "es", "ich", "mir", "mich", "wir", "uns", "sie", "ihr", "ihre", "ihren", "ihrer", "ihnen",
        "ihrem", "ihres", "mein", "meine", "meinen", "meiner", "meinem", "meines",
    )
)  # fmt: skip
_VORWORT_FENSTER = 64
# Das letzte Wort einer Zeile vor der Jahreszahl; dazwischen nur Leerraum ohne
# Zeilenumbruch und Zeichen, die weder Wortzeichen noch Satzzeichen sind
# ("seit (2021)", wie bei _FOLGEWORT).
_VORWORT = re.compile(r"(?<![^\W\d_])([^\W\d_]+)(?:[^\S\r\n]|[^\w\s.,;:!?])*\Z")
# Zwischen zwei Jahreszahlen: Strich, " bis " oder " und " ("zwischen 2019 und 2021").
_ZEITRAUM_TRENNER = r"(?:[^\S\r\n]*[–-][^\S\r\n]*|[^\S\r\n]+(?:bis|und)[^\S\r\n]+)"
_ZEITRAUM_DAVOR = re.compile(r"\b(?:19|20)\d{2}" + _ZEITRAUM_TRENNER + r"\Z", re.IGNORECASE)
_ZEITRAUM_DANACH = re.compile(_ZEITRAUM_TRENNER + r"(?:19|20)\d{2}(?!\d)", re.IGNORECASE)


def _jahr_ist_anzahl(text: str, start: int, ende: int) -> bool:
    """True, wenn die Jahreszahl text[start:ende] keinen Jahreskontext hat und
    deshalb als Anzahl der Art "zahl" gilt (Regeln 1 bis 4 oben)."""
    # Nur ein Fenster vor der Jahreszahl und nur ihre Zeile: das Wort davor ist
    # kurz, und ein Fenster haelt die Pruefung linear, auch bei einer langen
    # Zeile mit vielen Jahreszahlen. Pos/endpos schneiden den Text nicht ab,
    # "\b" und "(?<!...)" sehen also das Zeichen vor dem Fenster.
    fenster = max(0, start - _VORWORT_FENSTER)
    zeilenende = max(text.rfind("\n", fenster, start), text.rfind("\r", fenster, start))
    fenster = zeilenende + 1 if zeilenende >= 0 else fenster
    vorwort = _VORWORT.search(text, fenster, start)
    if vorwort is not None and vorwort.group(1).casefold() in _JAHRES_VORWOERTER:
        return False
    if _ZEITRAUM_DAVOR.search(text, fenster, start) or _ZEITRAUM_DANACH.match(text, ende):
        return False
    folgewort = _FOLGEWORT.match(text, ende)
    return folgewort is not None and _gefaltet(folgewort.group(1)) not in _FUNKTIONSWOERTER


@dataclass(frozen=True)
class Claim:
    text: str
    kind: str


def extract_claims(text: str) -> list[Claim]:
    text = zahlwoerter_als_ziffern(text)
    claims: list[Claim] = []
    seen: set[tuple[str, str]] = set()

    def add(value: str, kind: str) -> None:
        key = (value.casefold(), kind)
        if key not in seen:
            seen.add(key)
            claims.append(Claim(value, kind))

    for match in _jahr_treffer(text):
        add(match.group(0), "jahr")
    for match in _zahl_treffer(text):
        add(match.group(0), "zahl")
    for match in _TERM.finditer(text):
        value = match.group(0)
        if value.casefold() not in _STOPWORDS:
            add(value, "begriff")
    return claims


def _datum_spannen(text: str) -> list[tuple[int, int]]:
    """Die Stellen eines deutschen Datums, ISO-Datums, einer Monat/Jahr-Angabe
    oder Uhrzeit: Tag, Monat, Stunde und Minute darin sind keine Zahl-
    Behauptungen, die Jahreszahl darin bleibt eine Jahr-Behauptung."""
    return [
        match.span()
        for pattern in (_DATE, _ISO_DATE, _MONAT_JAHR, _TIME)
        for match in pattern.finditer(text)
    ]


def _in_spanne(spannen: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(von <= start and end <= bis for von, bis in spannen)


def _jahr_treffer(text: str) -> list[re.Match[str]]:
    """Jede Fundstelle einer Jahreszahl der Art "jahr": mit Jahreskontext (siehe
    _jahr_ist_anzahl) oder innerhalb eines Datums. Die übrigen Jahreszahlen
    sind Anzahlen und stehen in _zahl_treffer. `text` hat seine Zahlwörter
    schon als Ziffern (zahlwoerter_als_ziffern)."""
    spannen = _datum_spannen(text)
    return [
        match
        for match in _YEAR.finditer(text)
        if _in_spanne(spannen, match.start(), match.end())
        or not _jahr_ist_anzahl(text, match.start(), match.end())
    ]


def _zahl_treffer(text: str) -> list[re.Match[str]]:
    """Jede Fundstelle einer Zahl der Art "zahl" — ohne Jahreszahlen mit
    Jahreskontext (die sind "jahr", siehe _jahr_treffer), aber mit
    Jahreszahlen ohne ("2025 Tests"), und ohne Ziffern innerhalb eines
    deutschen Datums, eines ISO-Datums, einer Monat/Jahr-Angabe oder einer
    Uhrzeit. extract_claims und zahlen_mit_folgewort lesen beide hieraus, damit
    sie dieselben Zahlen sehen. `text` hat seine Zahlwörter schon als Ziffern
    (zahlwoerter_als_ziffern)."""
    spannen = _datum_spannen(text)
    return [
        match
        for match in _NUMBER.finditer(text)
        if not _in_spanne(spannen, match.start(), match.end())
        and (
            not _YEAR.fullmatch(match.group(0))
            or _jahr_ist_anzahl(text, match.start(), match.end())
        )
    ]


def zahlen_mit_folgewort(text: str) -> list[tuple[str, str | None]]:
    """Jede Fundstelle einer "zahl"-Behauptung (in Textreihenfolge, ohne
    Zusammenfassen) mit dem Wort direkt dahinter, so wie es im Text steht.
    None, wenn kein Wort folgt (Satzzeichen, Zeilenende, Ziffer), siehe
    _FOLGEWORT. Zahlwörter zählen als ihre Ziffern ("zwölf Jahre" -> ("12",
    "Jahre")), Jahreszahlen ohne Jahreskontext als Zahl ("2025 Tests")."""
    text = zahlwoerter_als_ziffern(text)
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
