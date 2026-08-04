from __future__ import annotations

import mimetypes
import re
from email.message import EmailMessage
from pathlib import Path

_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+[\w]")

# Adressen, an die eine Bewerbung nicht gehoert. Sie stehen in Anzeigen meist
# im Impressums- oder Datenschutzblock; eine Bewerbung dorthin landet nirgends.
_UNBRAUCHBAR = ("datenschutz", "privacy", "noreply", "no-reply", "donotreply",
                "impressum", "presse", "press", "abuse", "webmaster",
                "support", "sentry", "example.com")

# Adressen, die erkennbar fuer Bewerbungen gedacht sind. Stehen mehrere zur
# Wahl, gewinnt eine aus dieser Liste.
_BEWERBUNG = ("bewerbung", "bewerben", "karriere", "career", "jobs", "job",
              "recruiting", "recruitment", "personal", "hr", "talent")


def finde_bewerbungsadresse(text: str, eigene_adresse: str) -> str | None:
    """Sucht in einer Stellenanzeige die Adresse, an die eine Bewerbung geht.

    Gibt None zurueck, wenn keine brauchbare gefunden wird — das ist der
    Normalfall: von 1143 gesammelten Stellen hatten nur 71 ueberhaupt eine
    Adresse im Text."""
    eigene = (eigene_adresse or "").casefold()
    kandidaten = []
    for treffer in _MAIL.findall(text or ""):
        adresse = treffer.strip(".,;:)")
        klein = adresse.casefold()
        if klein == eigene:
            continue
        if any(wort in klein for wort in _UNBRAUCHBAR):
            continue
        kandidaten.append(adresse)

    if not kandidaten:
        return None
    for adresse in kandidaten:
        lokalteil = adresse.split("@", 1)[0].casefold()
        if any(wort in lokalteil for wort in _BEWERBUNG):
            return adresse
    return kandidaten[0]


def bewerbungskanal(text: str, eigene_adresse: str) -> str:
    """'email', wenn die Anzeige eine Bewerbungsadresse nennt, sonst 'portal'."""
    return "email" if finde_bewerbungsadresse(text, eigene_adresse) else "portal"


def build_eml(
    to: str,
    subject: str,
    body: str,
    attachments: list[Path],
    eml_path: Path,
    sender: str,
) -> Path:
    """Schreibt eine vollständige Mail als .eml. Ein Doppelklick öffnet sie
    als Entwurf im Mailprogramm; abgeschickt wird von Hand."""
    message = EmailMessage()
    message["To"] = to
    message["From"] = sender
    message["Subject"] = subject
    message.set_content(body)

    for path in attachments:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Anhang fehlt: {path}")
        guessed, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype or "octet-stream",
            filename=path.name,
        )

    eml_path = Path(eml_path)
    eml_path.parent.mkdir(parents=True, exist_ok=True)
    eml_path.write_bytes(bytes(message))
    return eml_path


def build_mappe(
    firma: str,
    rolle: str,
    stellen_url: str,
    anschreiben_text: str,
    anhaenge: list[Path],
    ordner: Path,
    empfaenger: str | None = None,
    formular: dict[str, str] | None = None,
) -> Path:
    """Legt eine Bewerbungsmappe für den Portalweg an: eine Anleitung neben den
    fertigen PDFs, mit Link, Anschreiben zum Einfügen und Prüfliste.

    Der Portalweg ist der Normalfall — die meisten Stellen nehmen keine
    E-Mail entgegen, sondern verlangen ein Webformular. Die Anleitung ersetzt
    das Absenden nicht, sie macht es zu einer Sache von zwei Minuten.

    Wie build_eml bricht die Funktion ab, wenn ein Anhang fehlt: lieber keine
    Mappe als eine, bei der still ein Zeugnis fehlt. Geschrieben wird erst,
    wenn alle Anhänge da sind.
    """
    fehlend = [Path(p) for p in anhaenge if not Path(p).exists()]
    if fehlend:
        raise FileNotFoundError(
            "Anhang fehlt: " + ", ".join(str(p) for p in fehlend)
        )

    ordner = Path(ordner)
    zeilen: list[str] = [
        f"# Bewerbung: {firma} — {rolle}",
        "",
    ]

    if empfaenger:
        zeilen += [
            "## Weg: E-Mail",
            "",
            f"Empfänger: **{empfaenger}**",
            "",
            "Im selben Ordner liegt eine fertige `.eml`. Doppelklick öffnet sie als",
            "Entwurf mit allen Anhängen. Auf dieser Maschine fragt Windows zuerst,",
            "mit welcher Outlook-Variante geöffnet werden soll — das ist kein Fehler.",
            "Prüfen, dann selbst absenden.",
        ]
    else:
        zeilen += [
            "## Weg: Portal",
            "",
            f"Bewerbungsseite: {stellen_url}",
            "",
            "Diese Stelle nimmt keine E-Mail entgegen. Seite öffnen, Formular",
            "ausfüllen, die unten gelisteten PDFs hochladen. Fragt das Formular nach",
            "einem Anschreibentext statt einer Datei, den Text aus diesem Dokument",
            "einfügen.",
        ]

    if formular:
        from .formular import offene_fragen

        zeilen += [
            "",
            "## Formular-Vorbelegung",
            "",
            "Diese Werte stammen aus dem Master-Profil und lassen sich direkt",
            "übernehmen:",
            "",
            "| Feld | Wert |",
            "|---|---|",
        ]
        for feld, wert in formular.items():
            zeilen.append(f"| {feld} | {wert} |")

        zeilen += [
            "",
            "### Diese Felder füllst du selbst aus",
            "",
            "Bewusst nicht vorbelegt — teils weil es Entscheidungen mit Folgen",
            "sind, teils weil es besonders schützenswerte Angaben sind, die in",
            "Deutschland freiwillig bleiben:",
            "",
        ]
        for frage in offene_fragen():
            zeilen.append(f"- **{frage['feld']}** — {frage['grund']}")

    zeilen += ["", "## Anhänge", ""]
    for pfad in anhaenge:
        zeilen.append(f"- `{Path(pfad).name}`")

    zeilen += [
        "",
        "## Anschreiben zum Einfügen",
        "",
        "```",
        anschreiben_text.strip(),
        "```",
        "",
        "## Vor dem Absenden prüfen",
        "",
        "- [ ] Firmenname und Rolle im Anschreiben stimmen",
        "- [ ] Alle Anhänge sind angehängt bzw. hochgeladen",
        "- [ ] Anrede stimmt (Ansprechpartner statt „Damen und Herren“, falls bekannt)",
        "- [ ] Nach dem Absenden: Zeile in `state/applications.jsonl` ergänzen",
        "",
    ]

    ordner.mkdir(parents=True, exist_ok=True)
    ziel = ordner / "BEWERBEN.md"
    ziel.write_text("\n".join(zeilen), encoding="utf-8")
    return ziel
