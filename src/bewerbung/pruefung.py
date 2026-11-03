"""Pflichtpruefungen eines Anschreiben-Entwurfs — deterministisch, ohne Modell.

    uv run python scripts/pruefe_anschreiben.py <ordner>
    uv run python scripts/pruefe_anschreiben.py <anschreiben.txt> <stelle.txt>

Mit einem Ordner werden <ordner>/anschreiben.txt und <ordner>/stelle.txt
genommen. Das Profil kommt aus dem Ordner von BEWERBUNG_PROFILE (Pfad zur
master.yaml), sonst aus profil/ im Repo.

Liegt im Ordner ein brief.json, prueft main wie die Zentrale bei der Annahme
(entwuerfe.pflichtpruefung): Betreff, Anrede und Gruss laufen durch dieselbe
Zahlenpruefung wie der Text, der Adressblock (Empfaenger, Datum) wird auf
verbotene Formulierungen geprueft, und der ganze Brief darf hoechstens
entwuerfe.MAX_WOERTER Woerter haben. Ein kaputtes brief.json ist ein
Bedienfehler (Exit 2, eine Zeile auf stderr). Ohne brief.json und beim
Zwei-Pfad-Aufruf prueft main nur den Text.

Teilt die unbelegten Fundstellen aus verify.uncovered() in zwei Gruppen:
  MUSS BELEGT SEIN  Zahlen, Jahre, Woerter mit Ziffern, Unterstrich oder einem
                    Grossbuchstaben im Wortinneren — Kennzahlen, Produkte,
                    Firmen, Repos. Hier darf nichts stehen bleiben.
  SICHTEN           gewoehnliche deutsche Hauptwoerter, die die Pruefung wegen
                    der Grossschreibung meldet. Sie blockieren nicht; die
                    Zentrale zeigt sie in der Freigabe-Nachricht an.

Bewusste Verschaerfungen gegenueber dem frueheren Skript:
  - Reine Zahlen aus der Stellenanzeige decken KEINE Zahl im Anschreiben.
    Sonst belegte "Ueber 400 Mitarbeitende" ein erfundenes "400 Agenten".
  - Zahl + Folgewort: zahl_kontexte (fakten.zahl_kontexte) ist Pflicht. Eine
    Zahl im Entwurf gilt nur als belegt, wenn das Profil dieselbe Zahl mit
    einem Wort desselben Stamms (erste fuenf Buchstaben) dahinter fuehrt —
    "20 — Spaces" belegt kein "20 Jahre" (auch nicht "20 (Jahre)" oder
    "20 *Jahre*"), "42 Agenten" deckt "42 Agent-Prozesse". Steht hinter der
    Zahl im Entwurf kein Wort (Satzzeichen, Zeilenende), reicht die Zahl
    allein. zahl_kontexte=None schaltet bewusst auf "Zahl allein" zurueck.
  - Bindestrich-Komposita werden segmentweise eingeordnet: "KI-Systeme" ist
    nur zu sichten, wenn "KI" belegt ist; "AWS-Systeme" bleibt MUSS, wenn
    "AWS" nirgends steht. (Frueher meldete die Heuristik jedes "-S" als MUSS.)

Ausgeschriebene Zahlen und Jahreszahlen, die Anzahlen sind, gehen nicht mehr
durch (A2.1; mit Autonomie liest niemand mehr jeden Brief). Profil und Entwurf
lesen ueber dieselben Funktionen in verify, die Regeln gelten auf beiden
Seiten gleich:
  - Zahlwoerter sind Zahlen: verify.zahlwort_wert liest deutsche
    Kardinalzahlen von 2 bis 999999 ("zwoelf", "fuenfzehn", "fuenfundzwanzig",
    "zweihundert", "tausendfuenfhundert", "zehntausend", "dreihunderttausend";
    auch mit Umlaut und ß: fünf, dreißig), dazu "Dutzend" (12) und
    "hunderte(n)"/"tausende(n)" (100/1000), und verify.zahlwoerter_als_ziffern
    uebersetzt sie vorab in Ziffern. Million und Milliarde (auch "Mio."/"Mrd.")
    zaehlen mit der Zahl davor ("zwei Millionen", "2 Mio.", "1,5 Millionen",
    "eine Milliarde" -> 2000000, 2000000, 1500000, 1000000000); ohne eine lesbare
    Zahl davor ("Millionen von Nutzern") ist das Mengenwort selbst die Zahl
    (1000000 bzw. 1000000000). Steht direkt hinter einem Zahlwort eine Endung
    aus verify._ZAHL_ENDUNGEN ("jaehr...", "jahres...", "fach", "mal", "monat...",
    "woech...", "taeg...", "stuend...", "minuet...", "koepf...", "stellig",
    "sprach...", "prozent...", "teilig", "seitig"), wird nur die Zahl zur Ziffer
    ("zwoelfjaehrige" -> "12jaehrige", "dreimal" -> "3mal", "dreimonatiges" ->
    "3monatiges", "fuenfkoepfig" -> "5koepfig"); die Endung ist das Folgewort, und
    "3 Monate" im Profil belegt "dreimonatiges" im Entwurf ueber den Stamm.
    "zwoelf Jahre" im Profil belegt "12 Jahre" im Entwurf und umgekehrt. Artikel
    ("ein", "eine", "eins": "ein Projekt") und Ordnungszahlen ("im zweiten Jahr")
    sind keine Zahlen, ebenso Woerter wie "Zweifel", "Dreieck", "Vierteljahr"
    oder "einmonatig"; ein Wort, das sich nicht als Zahlwort lesen laesst,
    bleibt unveraendert.
  - Eine Jahreszahl ist nur eine Jahresangabe ("jahr", nur auf Belegung der
    Zahl geprueft), wenn ein Jahreswort davor steht ("seit", "im Jahr", "ab",
    "bis", "von", "zwischen", ein Monatsname ...), sie in einem Zeitraum mit
    einer zweiten Jahreszahl steht ("2021–2023", "2019 bis 2021", "zwischen 2019
    und 2021"), ihr kein Wort folgt ("Abschluss 2020.") oder ihr Folgewort ein
    Funktionswort ist (Praeposition, Konjunktion, Artikel, Pronomen: "2019 bei
    BMW", "2021 und 2023"; ein Hauptwort der Stoppliste wie "Unternehmen", "Team"
    oder "Jahre" zaehlt nicht). Sonst ist sie eine Anzahl ("zahl", mit
    Folgewort): "2025 Tests" und "Fuer 2000 Unternehmen" fallen durch, auch wenn
    2025 oder 2000 als Jahr im Profil stehen, solange das Profil nicht dieselbe
    Zahl mit demselben Folgewort fuehrt. Die Regel raet nicht: "2019 begann ich"
    gilt als Anzahl, "Im Jahr 2019 begann ich" als Jahr. Datum, ISO-Datum und
    Monat/Jahr bleiben Jahresangaben.

Bekannte Grenzen (bleiben offen, siehe auch die Tests in test_verify.py):
  - Eine Anzahl, die wie eine Jahreszahl aussieht und zufaellig einer Jahreszahl
    aus dem Profil gleicht, geht durch, wenn ihr ein Jahreswort davor steht:
    "Von 2000 Nutzern" (von), "In 2000 Faellen" (in). Dort ist die Zahl nur
    gegen den Korpus geprueft.
  - Zwei Zahlen, die mit " und " verbunden sind und beide wie Jahreszahlen
    aussehen, gelten als Zeitraum und werden nur auf Belegung der Zahl geprueft,
    auch wenn sie Anzahlen meinen: "2019 und 2000 Kunden" geht durch, wenn das
    Profil die Jahre 2019 und 2000 nennt.
  - Zahlwoerter ueber 999999, "null", Brueche ("Viertel", "halbe Million" gilt
    als 1000000), Mengenwoerter im Plural ("Dutzende", "Zehntausende") und
    gesprochene Jahreszahlen ("neunzehnhundert...") bleiben Woerter. "2.5
    Millionen" (Punkt als Dezimaltrenner) wird nicht multipliziert; 2.5 und
    1000000 sind dort zwei Zahlen. "eine/einen" und "ein" allein sind nie eine
    Zahl.
  - Dekaden und Klammern gelten als Anzahl ("in den 2020er Jahren", "(2021)
    Berlin"): sie fallen durch, statt durchzugehen. Das ist die sichere Richtung.

Verbotene Formulierungen: Teilstring ohne Gross-/Kleinschreibung, Leerraum
(auch geschuetzte Leerzeichen und Tabulatoren) in Text und Formulierung zu
einem Leerzeichen zusammengefasst, Rand NICHT getrimmt — ein Leerzeichen am
Rand (" CTO" in cv-facts.json) verlangt dort eine Wortgrenze: Textanfang/-ende
oder ein Zeichen, das kein Buchstabe und keine Ziffer ist. " CTO" trifft also
"CTO" am Zeilenanfang und "(CTO)", aber nie "Vector".
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from bewerbung import verify
from bewerbung.anschreiben import AnschreibenFehler, Brief, klartext
from bewerbung.profil import ProfileError
from bewerbung.verify import Claim

_ANZEIGE_WORT = re.compile(r"[A-Za-zÄÖÜäöüß0-9_.+#-]{2,}")
_REINE_ZAHL = re.compile(r"[\d.,%+/-]+")
_EIGENNAME = re.compile(r"\d|_|.[A-ZÄÖÜ]")
_LEERRAUM = re.compile(r"\s+")
_REPO_PROFIL = Path(__file__).resolve().parents[2] / "profil"


@dataclass(frozen=True)
class Befund:
    muss: tuple[Claim, ...]
    sichten: tuple[Claim, ...]
    verboten: tuple[str, ...]
    woerter: int
    # Zahlen, die das Profil kennt, aber nur mit einem anderen Folgewort:
    # (Zahl, Folgewort im Entwurf) — fuer eine verstaendliche Befundzeile.
    folgewoerter: tuple[tuple[str, str], ...] = ()

    @property
    def ok(self) -> bool:
        return not self.muss and not self.verboten

    def zeile(self, claim: Claim, *, geschrieben: Sequence[str] = ()) -> str:
        """Die Befundzeile einer Behauptung aus `muss`. `geschrieben` sind die Woerter, mit denen
        der Entwurf die Zahl schreibt (verify.zahlwoerter_wie_geschrieben): "unbelegt (zahl): 12
        (zwölf)". Ohne sie steht die Ziffer allein, so wie `zeilen` sie fuer Werkstatt und Pult
        meldet."""
        zahl = claim.text if not geschrieben else f"{claim.text} ({', '.join(geschrieben)})"
        anders = dict(self.folgewoerter)
        if claim.kind == "zahl" and claim.text in anders:
            return f"unbelegt (zahl): {zahl} {anders[claim.text]} – im Profil nur mit anderem Wort"
        return f"unbelegt ({claim.kind}): {zahl}"

    def zeilen(self) -> tuple[str, ...]:
        zeilen = [self.zeile(claim) for claim in self.muss]
        zeilen += [f"verbotene Formulierung: {phrase.strip()}" for phrase in self.verboten]
        return tuple(zeilen)


def anzeige_begriffe(anzeige: str) -> set[str]:
    """Begriffe aus der Anzeige, die das Anschreiben aufgreifen darf — ohne
    reine Zahlen, mit den Teilen von Bindestrich-Woertern."""
    begriffe: set[str] = set()
    for wort in _ANZEIGE_WORT.findall(anzeige):
        for teil in {wort, wort.strip("."), *(t.strip(".") for t in wort.split("-"))}:
            if len(teil) >= 2 and not _REINE_ZAHL.fullmatch(teil):
                begriffe.add(teil)
    return begriffe


def _eigenname(wort: str) -> bool:
    return _EIGENNAME.search(wort) is not None


def _muss(claim: Claim, erlaubt: set[str]) -> bool:
    if claim.kind in ("zahl", "jahr"):
        return True
    teile = [teil for teil in claim.text.split("-") if teil]
    if len(teile) > 1:
        offen = [
            teil
            for teil in teile
            if teil.casefold() not in erlaubt and not verify.ist_stoppwort(teil)
        ]
        return any(_eigenname(teil) for teil in offen)
    return _eigenname(claim.text)


def _trifft(gefaltet: str, phrase: str) -> bool:
    """Eine Formulierung im zusammengefassten casefold-Text: Teilstring; ein
    Leerzeichen am Rand der Formulierung verlangt an diesem Rand eine
    Wortgrenze. Leerraum im Inneren der Formulierung zaehlt als ein
    Leerzeichen, wie im Text."""
    kern = _LEERRAUM.sub(" ", phrase.strip()).casefold()
    if not kern:
        return False
    links, rechts = phrase[:1].isspace(), phrase[-1:].isspace()
    start = gefaltet.find(kern)
    while start != -1:
        ende = start + len(kern)
        grenze_links = not links or start == 0 or not gefaltet[start - 1].isalnum()
        grenze_rechts = not rechts or ende == len(gefaltet) or not gefaltet[ende].isalnum()
        if grenze_links and grenze_rechts:
            return True
        start = gefaltet.find(kern, start + 1)
    return False


def verbotene_treffer(text: str, verboten: Iterable[str]) -> tuple[str, ...]:
    gefaltet = _LEERRAUM.sub(" ", text).casefold()
    return tuple(
        phrase for phrase in verboten if isinstance(phrase, str) and _trifft(gefaltet, phrase)
    )


def _abweichende_folgewoerter(
    text: str, zahl_kontexte: set[tuple[str, str]], unbelegt: set[Claim]
) -> dict[str, str]:
    """Zahlen, die das Profil kennt (nicht in unbelegt), bei denen aber
    mindestens eine Fundstelle ein Folgewort hat, dessen (Zahl, Stamm) das
    Profil nicht fuehrt — mit dem ersten solchen Folgewort. Fundstellen ohne
    Folgewort fallen auf die Pruefung der Zahl allein zurueck."""
    abweichend: dict[str, str] = {}
    for zahl, wort in verify.zahlen_mit_folgewort(text):
        if (
            wort is not None
            and (zahl, verify.wortstamm(wort)) not in zahl_kontexte
            and Claim(zahl, "zahl") not in unbelegt
        ):
            abweichend.setdefault(zahl, wort)
    return abweichend


def pruefe_entwurf(
    text: str,
    anzeige: str,
    korpus: set[str],
    verboten: Iterable[str],
    *,
    zahl_kontexte: set[tuple[str, str]] | None,
) -> Befund:
    """Prueft den gedruckten Klartext des Entwurfs.

    zahl_kontexte (aus fakten.zahl_kontexte) ist Pflicht und schaltet die
    Zahl+Folgewort-Regel ein. Nur ein ausdrueckliches None prueft eine Zahl
    allein gegen den Korpus."""
    rein = klartext(text)
    begriffe = anzeige_begriffe(anzeige)
    erlaubt = {wert.casefold() for wert in korpus} | {wert.casefold() for wert in begriffe}
    offen = verify.uncovered(rein, korpus, begriffe)
    folgewoerter: dict[str, str] = {}
    if zahl_kontexte is not None:
        unbelegt = set(offen)
        folgewoerter = _abweichende_folgewoerter(rein, zahl_kontexte, unbelegt)
        offen = [
            claim
            for claim in verify.extract_claims(rein)
            if claim in unbelegt or (claim.kind == "zahl" and claim.text in folgewoerter)
        ]
    return Befund(
        muss=tuple(claim for claim in offen if _muss(claim, erlaubt)),
        sichten=tuple(claim for claim in offen if not _muss(claim, erlaubt)),
        verboten=verbotene_treffer(rein, verboten),
        woerter=len(rein.split()),
        folgewoerter=tuple(folgewoerter.items()),
    )


def profilverzeichnis_aus_umgebung() -> Path:
    """Ordner von BEWERBUNG_PROFILE (Pfad zur master.yaml, wie in der Zentrale
    und im Container), sonst profil/ im Repo."""
    profil_datei = os.environ.get("BEWERBUNG_PROFILE")
    return Path(profil_datei).parent if profil_datei else _REPO_PROFIL


def _lade_brief(pfad: Path) -> Brief | None:
    """Briefdaten aus brief.json; None, wenn die Datei fehlt. Eine kaputte Datei
    wirft AnschreibenFehler mit einer Zeile "<Dateiname>: ..." — nie den Text der
    JSON- oder Dekodierfehler (wie cli.py bei entwurf-einreichen: Dateiname,
    Zeile und Spalte)."""
    if not pfad.exists():
        return None
    try:
        # utf-8-sig wie anschreiben.main und entwurf-einreichen: Ein BOM (Notepad,
        # PowerShell) ist kein Text, aber json.loads bricht daran.
        daten = json.loads(pfad.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise AnschreibenFehler(f"{pfad.name}: nicht als UTF-8 lesbar") from None
    except json.JSONDecodeError as fehler:
        raise AnschreibenFehler(
            f"{pfad.name}: kein gueltiges JSON (Zeile {fehler.lineno}, Spalte {fehler.colno})"
        ) from None
    return Brief.aus_dict(daten)


def main(argv: list[str] | None = None) -> int:
    from bewerbung import fakten

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    argumente = list(sys.argv[1:] if argv is None else argv)
    brief_json: Path | None = None
    if len(argumente) == 1:
        ordner = Path(argumente[0])
        brief_pfad, anzeige_pfad = ordner / "anschreiben.txt", ordner / "stelle.txt"
        brief_json = ordner / "brief.json"
    elif len(argumente) == 2:
        brief_pfad, anzeige_pfad = Path(argumente[0]), Path(argumente[1])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        anzeige = anzeige_pfad.read_text(encoding="utf-8") if anzeige_pfad.exists() else ""
        text = brief_pfad.read_text(encoding="utf-8")
        brief = _lade_brief(brief_json) if brief_json is not None else None
        profil_verzeichnis = profilverzeichnis_aus_umgebung()
        korpus = fakten.korpus(profil_verzeichnis)
        verboten = fakten.verbotene_formulierungen(profil_verzeichnis)
        zahl_kontexte = fakten.zahl_kontexte(profil_verzeichnis)
    except (ProfileError, AnschreibenFehler, OSError, UnicodeDecodeError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    if not anzeige:
        print("Hinweis: keine stelle.txt — Begriffe aus der Anzeige gelten als unbelegt.")
    zu_lang = ""
    if brief is None:
        befund = pruefe_entwurf(text, anzeige, korpus, verboten, zahl_kontexte=zahl_kontexte)
        woerter = befund.woerter
    else:
        # entwuerfe importiert dieses Modul auf Modulebene: erst hier, nicht oben.
        from bewerbung.zentrale.entwuerfe import MAX_WOERTER, pflichtpruefung

        pflicht = pflichtpruefung(
            text,
            brief,
            anzeige,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
        )
        befund, woerter = pflicht.befund, pflicht.woerter
        if woerter > MAX_WOERTER:
            zu_lang = f"ZU LANG: {woerter} Woerter > {MAX_WOERTER} (ganzer Brief)"
    anders = dict(befund.folgewoerter)
    print("Woerter:", woerter)
    if zu_lang:
        print(zu_lang)
    print()
    print(f"MUSS BELEGT SEIN ({len(befund.muss)}):")
    for claim in befund.muss:
        hinweis = ""
        if claim.kind == "zahl" and claim.text in anders:
            hinweis = f" vor {anders[claim.text]!r} – im Profil nur mit anderem Wort"
        print("  -", claim.kind, repr(claim.text) + hinweis)
    print()
    print(f"VERBOTENE FORMULIERUNGEN ({len(befund.verboten)}):")
    for phrase in befund.verboten:
        print("  -", repr(phrase))
    print()
    print(f"SICHTEN ({len(befund.sichten)} gewoehnliche Hauptwoerter):")
    print("  " + ", ".join(claim.text for claim in befund.sichten))
    return 0 if befund.ok and not zu_lang else 1


if __name__ == "__main__":
    raise SystemExit(main())
