"""Absende-Erkennung im Portalfenster.

Der Bot klickt nie auf "Absenden". Das Init-Skript beobachtet nur; der Worker
fragt je Anfrage ``ist_absendeanfrage`` und bewertet die zugehoerige Antwort
mit ``ergebnis``. "Unklar" entsteht hier nie, sondern erst beim Sitzungsende
ohne erkanntes Absenden.

Scharf macht nur eine Positivliste (R42): ein Knopf mit starker Absende-Beschriftung
(``TEXT_MUSTER``, ``ECHT_MUSTER``) oder der ausdrueckliche Submit des Bewerbungsformulars, das
der Worker beim Fuellen markiert (``FORMULAR_MARKE``). Schritt-, Upload- und Nebenknoepfe
("Hinzufügen", "Entwurf speichern") nie, ausser ``ECHT_MUSTER`` trifft (R24, R27a, R59). Ab dem
ersten Treffer sammelt die Erkennung passende Anfragen zu einer Gruppe, bis der Worker sie
schliesst (``SAMMEL_S`` Ruhe, neues Dokument im Hauptrahmen, Felix' Eingabe nach einem
Fehlschlag); Beacons gehoeren nie dazu. `abgeschickt` ist eine Gruppe nur, wenn alle Mitglieder
Erfolg hatten (R58, im Worker). Bei arbeitnow zaehlt nur der Absende-Endpunkt aus Spec §9
(``ENDPUNKTE``).

Knoepfe, die nicht schaerfen, aber absenden koennten, starten den Nachlauf (``startet_nachlauf``,
Binding ``__bewerbung_nachlauf``): NIE mit ECHT oder TEXT und jeder unbekannte Knopf, der keiner
bekannten Nicht-Absende-Klasse angehoert (R72, R74). Nicht-GET an den Formular-Host setzt dann
die Marke, nie `abgeschickt`. Ein Klick, den die Seite per Skript ausloest (``isTrusted`` false),
schaerft nie; auf einen Knopf, der schaerfen oder den Nachlauf starten wuerde, startet er den
Nachlauf mit dem Argument ``"unecht"`` (vor der Uebergabe kein Zweifel, R76b). Ein
Submit-Ereignis ist in Chromium auch dann echt, wenn ein Skript der Seite es ausloest: Ohne Knopf
(``submitter``) schaerft es nie und startet den Nachlauf als ``"unecht"``; mit Knopf schaerft es
nur binnen 1000 ms nach Felix' echtem Klick auf diesen Knopf oder nach seinem Enter in einem
textartigen Feld, wenn der Knopf der Standardknopf dessen Formulars ist, dieses Formular sendet
und der Submit noch in derselben Aufgabe kommt; sonst zaehlt es wie ein unechter Klick auf den
Knopf (R76c, R76f). Knopf des Klicks sowie Formular und Standardknopf des Enter stehen beim Klick
bzw. keydown fest; ein spaeterer Umbau der Seite aendert sie nicht (R76g). Das Skript sichert
beim Start, vor jedem Skript der Seite, die nativen Methoden und Getter, die es braucht; was die
Seite danach ueberschreibt, aendert keine Entscheidung (R76f). Die Listener haengen am
``window`` in der capture-Phase und stehen dort als erste: Eine Seite, die ein Ereignis schon am
window stoppt, verbirgt es nicht (R77d). Offen bleibt
Absenden ueber Elemente, die nicht knopf-artig sind (``<a>``, ``<div>`` mit Skript), ohne
Seitenwechsel und ohne Skript-Klick auf einen Knopf (T13).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

Ausgang = Literal["abgeschickt", "fehlgeschlagen"]

SCHARF_S = 60.0
# Nach der letzten Anfrage einer Absende-Gruppe (fertig, keine neue): so lange Ruhe, dann
# schliesst die Gruppe und der Worker bewertet sie als Ganzes (R42, R58).
SAMMEL_S = 2.0
_MAX_LESEN = 1024 * 1024
_LESENDE_METHODEN = frozenset({"GET", "HEAD", "OPTIONS"})
# sendBeacon (Playwright: Ressourcentyp "ping") gehoert nie zu einer Absende-Gruppe (R58).
_NIE_IN_GRUPPE = frozenset({"ping", "beacon"})
_STANDARD_PORTS = {"http": 80, "https": 443}
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
     "param", "source", "track", "wbr"}
)

DIENSTE: Mapping[str, frozenset[str]] = {
    "arbeitnow": frozenset({"www.arbeitnow.com", "arbeitnow.com"}),
}
# Kennt die Spec den Absende-Endpunkt eines Portals, zaehlt nur er (Pfad, ganz; R42, Spec §9).
ENDPUNKTE: Mapping[str, re.Pattern[str]] = {
    "arbeitnow": re.compile(r"/api/[^/]+/send_application/?"),
}
# Diese Eigenschaft setzt der Worker nach dem Fuellen am Bewerbungsformular (R42).
FORMULAR_MARKE = "__bewerbung_formular"

# Schritt-Knoepfe mehrseitiger Formulare ("Weiter", "Zurueck", "Speichern"; Anfang der
# Beschriftung, R24) und Upload-Knoepfe ("hochladen", "Datei auswaehlen"; irgendwo in der
# Beschriftung, R27a) machen die Erkennung nicht scharf, ausser die Beschriftung sagt selbst,
# dass sie absendet (ECHT_MUSTER).
SCHRITT_MUSTER = (
    r"^(weiter|nächste|next|continue|fortfahren|zurück|back|vorherige|previous|speichern|save)"
)
UPLOAD_MUSTER = r"hochlad|upload|anhang|anhäng|attach|datei|durchsuchen|browse|auswählen|choose"
# Nebenknoepfe servergerenderter Formulare (Umantis): "Hinzufügen", "Entfernen", "Entwurf
# speichern" sind dort Submit-Knoepfe mit Navigation und 200-HTML. Irgendwo in der Beschriftung;
# sie schaerfen nie, auch als Submit des markierten Formulars (R59).
NEBEN_MUSTER = (
    r"hinzufüg|hinzufueg|add\b|entfern|remove|lösch|loesch|delete|speicher|save|entwurf|"
    r"draft|zurück|zurueck|back\b|vorschau|preview|abbrech|cancel"
)
# Kombinierte Beschriftungen ("Speichern und absenden", "Save & submit", "Preview and submit",
# "Daten speichern und bewerben") senden selbst ab und schaerfen trotz Schritt-/Nebenmuster;
# "Speichern" allein, "Entwurf speichern", "Speichern und weiter" nie (R69).
ECHT_MUSTER = (
    r"absend|abschick|bewerbung (ab)?senden|submit application|"
    r"(speicher\w*|save|preview|vorschau)\s+(und|and|&)\s+(ab)?(senden|send|submit|bewerben|apply)\b"
)
# Entwurf, spaeter: Diese Knoepfe senden nicht ab, auch wenn ECHT trifft ("Save & send draft",
# "Save and submit later"). Irgendwo in der Beschriftung, vor jeder anderen Regel (R71); auch
# "Entwürfe", "later" nur am Wortanfang ("collateral" ist kein spaeter, R74b d).
NIE_MUSTER = r"entw(u|ü|ue)rf|draft|später|spaeter|\blater"
# Starke Absende-Beschriftung (R42): Nur sie oder der ausdrueckliche Submit des erkannten
# Bewerbungsformulars schaerft.
TEXT_MUSTER = r"bewerb|apply|absenden|senden|submit"
# Anmelde-Knoepfe (Login, Registrierung, Passwort): nur Ausschluss fuer "unbekannt", sie starten
# keinen Nachlauf. Schaerfen nie ueber dieses Muster und aendern `schaerft` nicht (R74a).
ANMELDE_MUSTER = r"anmeld|einlogg|login|log in|sign in|sign up|registrier|passwort|password"


def ist_beacon(art: str) -> bool:
    """sendBeacon (Playwright-Ressourcentyp `ping`, auch `beacon`): nie Absenden, weder in einer
    Gruppe (R58) noch im Nachlauf nach einem entschaerften Klick (R70)."""
    return art.strip().lower() in _NIE_IN_GRUPPE


def schaerft_nicht(beschriftung: str) -> bool:
    """Die Ausnahme aus ``ABSENDE_SKRIPT`` in Python (dieselben Muster): True heisst, der Klick
    auf einen Knopf mit dieser Beschriftung macht die Erkennung nie scharf (R24, R27a, R59).
    Entwurf und spaeter schaerfen nie, auch nicht ueber ECHT (R71)."""
    text = " ".join(beschriftung.split())
    if re.search(NIE_MUSTER, text, re.IGNORECASE):
        return True
    ausgenommen = any(
        re.search(muster, text, re.IGNORECASE)
        for muster in (SCHRITT_MUSTER, UPLOAD_MUSTER, NEBEN_MUSTER)
    )
    return ausgenommen and not re.search(ECHT_MUSTER, text, re.IGNORECASE)


def startet_nachlauf(beschriftung: str) -> bool:
    """`startetNachlauf` aus ``ABSENDE_SKRIPT`` in Python: Der Klick auf einen Knopf mit dieser
    Beschriftung schaerft nie, startet aber den Nachlauf wie ein entschaerfter Klick (R70):
    Nicht-GET an den Formular-Host setzt dann die Marke, das Ende ist `absenden_unklar`.

    - NIE und (ECHT oder TEXT): "Entwurf verwerfen und Bewerbung absenden", "Jetzt bewerben,
      Unterlagen später nachreichen" (R72, R74b a). NIE allein nie ("Entwurf speichern").
    - Unbekannter Knopf (R74a): kein Absende-Muster und keine bekannte Nicht-Absende-Klasse
      (Schritt, Upload, Nebenknopf, Anmeldung), etwa "Fertig", "Los", "Bestätigen", auch ohne
      Beschriftung.

    Schaerft der Knopf als Submit des markierten Formulars (`schaerft(..., formular_submit=True)`),
    gilt das zuerst; das Skript fragt `schaerft` vor dieser Regel."""
    text = " ".join(beschriftung.split())

    def trifft(muster: str) -> bool:
        return re.search(muster, text, re.IGNORECASE) is not None

    if trifft(NIE_MUSTER):
        return trifft(ECHT_MUSTER) or trifft(TEXT_MUSTER)
    # TEXT oder ECHT schaerft (oder ist mit Schritt/Upload/Neben ausgenommen); die anderen sind
    # die bekannten Nicht-Absende-Klassen. Trifft nichts davon, ist der Knopf unbekannt.
    klassen = (TEXT_MUSTER, ECHT_MUSTER, SCHRITT_MUSTER, UPLOAD_MUSTER, NEBEN_MUSTER, ANMELDE_MUSTER)
    return not any(trifft(muster) for muster in klassen)


def schaerft(beschriftung: str, *, formular_submit: bool = False) -> bool:
    """Die Positivliste aus ``ABSENDE_SKRIPT`` in Python (R42): True heisst, Klick oder Submit
    ueber diesen Knopf macht die Erkennung scharf. `formular_submit`: Der Knopf ist ein
    ausdruecklicher Submit (`type=submit`) des vom Worker markierten Bewerbungsformulars."""
    text = " ".join(beschriftung.split())
    if schaerft_nicht(text):
        return False
    if re.search(TEXT_MUSTER, text, re.IGNORECASE) or re.search(ECHT_MUSTER, text, re.IGNORECASE):
        return True
    return formular_submit


ABSENDE_SKRIPT = r"""
(() => {
  // Native Primitive, gesichert beim Start (R76f): Das Init-Skript laeuft vor jedem Skript der
  // Seite. Was die Seite danach ueberschreibt (performance.now, Node.prototype.contains, closest,
  // getAttribute, RegExp.prototype.test, Getter wie target oder key, setTimeout), aendert keine
  // Entscheidung, denn das Skript ruft nur diese Kopien auf. Fehlt eine, meldet es nichts.
  let N = null;
  try {
    const binde = (f) => Function.prototype.call.bind(f);
    const lies = (proto, name) => binde(Object.getOwnPropertyDescriptor(proto, name).get);
    N = {
      exec: binde(RegExp.prototype.exec),
      zeit: lies(Event.prototype, "timeStamp"),
      ziel: lies(Event.prototype, "target"),
      taste: lies(KeyboardEvent.prototype, "key"),
      submitter: lies(SubmitEvent.prototype, "submitter"),
      text: lies(Node.prototype, "textContent"),
      attr: binde(Element.prototype.getAttribute),
      naechstes: binde(Element.prototype.closest),
      alle: binde(Document.prototype.querySelectorAll),
      anzahl: lies(NodeList.prototype, "length"),
      eingabeTyp: lies(HTMLInputElement.prototype, "type"),
      eingabeWert: lies(HTMLInputElement.prototype, "value"),
      eingabeFormular: lies(HTMLInputElement.prototype, "form"),
      knopfTyp: lies(HTMLButtonElement.prototype, "type"),
      knopfFormular: lies(HTMLButtonElement.prototype, "form"),
      klein: binde(String.prototype.toLowerCase),
      spaeter: Function.prototype.bind.call(setTimeout, window),
      definiere: Object.defineProperty,
      leer: Object.create,
    };
  } catch (e) { N = null; }
  if (!N) { return; }
  const melde = (name, art) => {
    try {
      if (typeof window[name] !== "function") { return; }
      if (art) { window[name](art); } else { window[name](); }
    } catch (e) { /* nie die Seite stoeren */ }
  };
  // Die Muster bekommen ein eigenes `test` ueber die gesicherte exec: `NIE.test(b)` ruft so nie
  // RegExp.prototype.test oder .exec der Seite.
  const muster = (re) => {
    N.definiere(re, "test", { value: (s) => N.exec(re, s) !== null });
    return re;
  };
  const TEXT = muster(/__TEXT__/i);
  const SCHRITT = muster(/__SCHRITT__/i);
  const UPLOAD = muster(/__UPLOAD__/i);
  const NEBEN = muster(/__NEBEN__/i);
  const ECHT = muster(/__ECHT__/i);
  const NIE = muster(/__NIE__/i);
  const ANMELDE = muster(/__ANMELDE__/i);
  const MARKE = "__MARKE__";
  // Element-Art ueber die gesicherten Getter (wirft fuer jedes andere Element).
  const istEingabe = (el) => { try { N.eingabeTyp(el); return true; } catch (e) { return false; } };
  const istKnopf = (el) => { try { N.knopfFormular(el); return true; } catch (e) { return false; } };
  const formularVon = (el) => {
    try { return N.eingabeFormular(el); } catch (e) { /* kein input */ }
    try { return N.knopfFormular(el); } catch (e) { /* kein button */ }
    return null;
  };
  // Knopf-artig: auch input[type=button] und input[type=image] (R74a). Andere Elemente (<a>,
  // <div> mit Skript) zaehlen nicht; das bleibt offen (V7, T13).
  const knopfVon = (el) => {
    try {
      if (!el) { return null; }
      return N.naechstes(el, "button, input[type=submit], input[type=button], input[type=image], [role=button]");
    } catch (e) { return null; }
  };
  // Leerraum zusammenfassen wie replace(/\s+/g, " ").trim(), nur ueber die gesicherte exec.
  const WORT = /\S+/g;
  const normal = (t) => {
    let aus = "";
    WORT.lastIndex = 0;
    for (let m = N.exec(WORT, t); m !== null; m = N.exec(WORT, t)) {
      aus = aus === "" ? m[0] : aus + " " + m[0];
    }
    return aus;
  };
  // Beschriftung: Text des Knopfs, bei input value, sonst alt; zuletzt aria-label.
  const beschriftung = (k) => {
    try {
      const eingabe = istEingabe(k);
      let t = normal((eingabe ? N.eingabeWert(k) : N.text(k)) || "");
      if (eingabe && t === "") { t = normal(N.attr(k, "alt") || ""); }
      if (t === "") { t = normal(N.attr(k, "aria-label") || ""); }
      return t;
    } catch (e) { return ""; }
  };
  // Das Bewerbungsformular, das der Worker nach dem Fuellen markiert hat.
  const erkannt = (f) => {
    try { return !!f && f[MARKE] === true; } catch (e) { return false; }
  };
  // Ausdruecklicher Submit-Knopf (type=submit) des erkannten Formulars; der typlose <button>
  // zaehlt nicht (R42).
  const formularSubmit = (k) => {
    try {
      const typ = N.klein(N.attr(k, "type") || "");
      if (!((istEingabe(k) || istKnopf(k)) && typ === "submit")) { return false; }
      return erkannt(formularVon(k) || N.naechstes(k, "form"));
    } catch (e) { return false; }
  };
  // Positivliste (R42): starke Beschriftung oder Submit des erkannten Formulars. Schritt-,
  // Upload- und Nebenknoepfe nie, ausser die Beschriftung sagt selbst, dass sie absendet
  // (R24, R27a, R59). Entwurf und spaeter nie, auch nicht ueber ECHT (R71).
  const schaerft = (k) => {
    if (!k) { return false; }
    const b = beschriftung(k);
    if (NIE.test(b)) { return false; }
    if ((SCHRITT.test(b) || UPLOAD.test(b) || NEBEN.test(b)) && !ECHT.test(b)) { return false; }
    if (TEXT.test(b) || ECHT.test(b)) { return true; }
    return formularSubmit(k);
  };
  // Schaerft nie, startet aber den Nachlauf im Worker: NIE und (ECHT oder TEXT) (R72, R74b a)
  // oder ein unbekannter Knopf, der weder schaerft noch einer bekannten Nicht-Absende-Klasse
  // angehoert (Schritt, Upload, Nebenknopf, Anmeldung; R74a).
  const startetNachlauf = (k) => {
    if (!k) { return false; }
    const b = beschriftung(k);
    if (NIE.test(b)) { return ECHT.test(b) || TEXT.test(b); }
    return !(TEXT.test(b) || ECHT.test(b) || SCHRITT.test(b) || UPLOAD.test(b) || NEBEN.test(b)
             || ANMELDE.test(b));
  };
  const aufAbsenden = () => {
    if (typeof window.__bewerbung_absenden === "function") { melde("__bewerbung_absenden"); }
  };
  // `art` "unecht": nicht Felix, sondern ein Skript der Seite (R76b); vor der Uebergabe kein
  // Zweifel.
  const aufNachlauf = (art) => {
    if (typeof window.__bewerbung_nachlauf === "function") { melde("__bewerbung_nachlauf", art); }
  };
  const aufEingabe = () => {
    if (typeof window.__bewerbung_eingabe === "function") { melde("__bewerbung_eingabe"); }
  };
  // Klick oder Submit ueber einen Knopf: schaerft, startet den Nachlauf oder nichts.
  const knopfMelden = (k) => {
    if (schaerft(k)) { aufAbsenden(); }
    else if (startetNachlauf(k)) { aufNachlauf(); }
  };
  // Dasselbe fuer einen Klick, den die Seite per Skript ausloest (kein echtes Ereignis): Er
  // schaerft nie. Wuerde der Knopf schaerfen oder den Nachlauf starten, startet er den Nachlauf
  // als "unecht" (Felix klickte vielleicht ein <div>, dessen Skript den Knopf klickt); Knoepfe
  // der Ausschlussklassen melden nichts (R76b).
  const unechtMelden = (k) => {
    if (schaerft(k) || startetNachlauf(k)) { aufNachlauf("unecht"); }
  };
  // Nur echte Ereignisse (isTrusted) zaehlen als Felix: Eingabe und Dateiauswahl, die das Portal
  // selbst ausloest, entschaerfen nicht und beenden keinen Nachlauf (R74b f). isTrusted ist eine
  // eigene, unveraenderliche Eigenschaft jedes Ereignisses; die Seite kann sie nicht ueberschreiben.
  const echt = (ev) => !!ev && ev.isTrusted === true;
  // Felix' letzte echte Geste (R76c, R76f, R76g). Ein Submit-Ereignis ist auch dann echt, wenn
  // ein Skript der Seite es ausloest; es schaerft darum nur
  // - binnen GESTE_MS nach Felix' Klick auf genau diesen Knopf (Zeit aus den Zeitstempeln der
  //   Ereignisse), oder
  // - nach Enter in einem textartigen input, wenn der Knopf der Standardknopf dessen Formulars
  //   ist und dieses Formular sendet, und nur bis zum Ende dieser Aufgabe: keydown merkt Feld,
  //   Formular und Standardknopf, keypress setzt die Marke (darin loest Chromium den impliziten
  //   Submit synchron aus; keydown und keypress kommen von einer echten Tastatur in getrennten
  //   Aufgaben), setTimeout(0) loescht sie.
  // Der Knopf des Klicks und Formular und Standardknopf des Enter stehen beim Klick bzw. keydown
  // fest (R76g): Baut die Seite danach um (Element in den Absende-Knopf umhaengen, form-Attribut,
  // Reihenfolge der Knoepfe), zaehlt beim Submit nur noch die Identitaet.
  const GESTE_MS = 1000;
  const DOK = document;
  let klickKnopf = null;
  let klickUm = -Infinity;
  let enterGeste = null;
  let enterMarke = null;
  const TEXTARTIG = N.leer(null);
  for (const typ of ["text", "search", "url", "tel", "email", "password", "number", "date",
                     "month", "week", "time", "datetime-local"]) { TEXTARTIG[typ] = true; }
  const textfeld = (el) => { try { return TEXTARTIG[N.eingabeTyp(el)] === true; } catch (e) { return false; } };
  const sendeKnopf = (el) => {
    try { const typ = N.eingabeTyp(el); return typ === "submit" || typ === "image"; } catch (e) { /* kein input */ }
    try { return N.knopfTyp(el) === "submit"; } catch (e) { return false; }
  };
  // Der Standardknopf von f: der Submit-Knopf, den der Browser als :default fuehrt und dessen
  // Formular f ist (auch ueber das form-Attribut ausserhalb von f).
  const standardknopf = (f) => {
    try {
      const liste = N.alle(DOK, "button:default, input:default");
      const n = N.anzahl(liste);
      for (let i = 0; i < n; i += 1) {
        const el = liste[i];
        if (sendeKnopf(el) && formularVon(el) === f) { return el; }
      }
    } catch (e) { /* keiner */ }
    return null;
  };
  const enterGesteVon = (feld) => {
    if (!feld || !textfeld(feld)) { return null; }
    const formular = formularVon(feld);
    const knopf = formular ? standardknopf(formular) : null;
    return knopf ? { feld: feld, formular: formular, knopf: knopf } : null;
  };
  const nachGeste = (k, ev) => {
    if (klickKnopf !== null && k === klickKnopf && N.zeit(ev) - klickUm <= GESTE_MS) { return true; }
    return enterMarke !== null && k === enterMarke.knopf && N.ziel(ev) === enterMarke.formular;
  };
  // Alle Listener am window, capture (R77d): Das Init-Skript laeuft vor jedem Skript der Seite,
  // seine Listener stehen dort als erste und sehen jedes Ereignis, auch wenn die Seite es am
  // window stoppt. Das Ziel kommt immer aus dem gesicherten `target`, nie aus `currentTarget`.
  // Ein input-Listener fehlt mit Absicht: execCommand der Seite erzeugt echte input-Ereignisse.
  window.addEventListener("submit", (ev) => {
    try {
      if (!ev) { return; }
      let k = null;
      try { k = N.submitter(ev); } catch (e) { k = null; }
      // Ohne Knopf kommt der Submit von einem Skript der Seite (Felix' Enter laeuft ueber den
      // Standardknopf): nie scharf, auch im markierten Formular nicht; Nachlauf als "unecht".
      if (!k) { aufNachlauf("unecht"); return; }
      // Mit Knopf nur nach Felix' Geste wie der Klick, sonst wie ein unechter Klick (R76c).
      if (echt(ev) && nachGeste(k, ev)) { knopfMelden(k); } else { unechtMelden(k); }
    } catch (e) {}
  }, true);
  window.addEventListener("click", (ev) => {
    try {
      if (!ev) { return; }
      const k = knopfVon(N.ziel(ev));
      if (echt(ev)) { klickKnopf = k; klickUm = N.zeit(ev); }
      if (!k) { return; }
      if (echt(ev)) { knopfMelden(k); } else { unechtMelden(k); }
    } catch (e) {}
  }, true);
  window.addEventListener("keydown", (ev) => {
    try {
      if (!echt(ev)) { return; }
      enterGeste = null;
      if (N.taste(ev) === "Enter") { enterGeste = enterGesteVon(N.ziel(ev)); }
      aufEingabe();
    } catch (e) {}
  }, true);
  window.addEventListener("keypress", (ev) => {
    try {
      if (!echt(ev) || N.taste(ev) !== "Enter") { return; }
      const geste = enterGeste;
      if (geste === null || N.ziel(ev) !== geste.feld) { return; }
      enterMarke = geste;
      N.spaeter(() => { if (enterMarke === geste) { enterMarke = null; } }, 0);
    } catch (e) {}
  }, true);
  window.addEventListener("pointerdown", (ev) => { try { if (echt(ev)) { aufEingabe(); } } catch (e) {} }, true);
  // Der native Dateidialog erzeugt kein pointerdown/keydown in der Seite: Die Auswahl selbst
  // meldet Eingabe und entschaerft so einen offenen Klick ohne Anfrage.
  window.addEventListener("change", (ev) => {
    try {
      const el = echt(ev) ? N.ziel(ev) : null;
      if (el && istEingabe(el) && N.eingabeTyp(el) === "file") { aufEingabe(); }
    } catch (e) {}
  }, true);
})();
""".replace("__SCHRITT__", SCHRITT_MUSTER).replace("__UPLOAD__", UPLOAD_MUSTER).replace(
    "__NEBEN__", NEBEN_MUSTER
).replace("__ECHT__", ECHT_MUSTER).replace("__NIE__", NIE_MUSTER).replace(
    "__TEXT__", TEXT_MUSTER
).replace("__ANMELDE__", ANMELDE_MUSTER).replace(
    "__MARKE__", FORMULAR_MARKE
)

# Markiert das Formular (oder die Formulare) mit den gefuellten Feldern als Bewerbungsformular
# (R42). Argument: die Feld-IDs des Plans (id, sonst name).
FORMULAR_MARKIEREN = (
    "(ids) => {\n"
    "  let n = 0;\n"
    "  for (const id of ids || []) {\n"
    "    let el = null;\n"
    "    try { el = document.getElementById(id) || document.getElementsByName(id)[0] || null; }\n"
    "    catch (e) { el = null; }\n"
    "    const f = el && (el.form || (typeof el.closest === 'function' ? el.closest('form') : null));\n"
    f"    if (f && f['{FORMULAR_MARKE}'] !== true) {{ f['{FORMULAR_MARKE}'] = true; n += 1; }}\n"
    "  }\n"
    "  return n;\n"
    "}"
)


def _nicht_leer(wert: object) -> bool:
    if isinstance(wert, (list, dict, str)):
        return len(wert) > 0
    return False


def _json_fehler(daten: object) -> bool:
    if not isinstance(daten, dict):
        return False
    if _nicht_leer(daten.get("errors")) or _nicht_leer(daten.get("validation_errors")):
        return True
    if daten.get("error"):  # Wahrheitswert: 0, False, null, "", [] und {} sind kein Fehler (R48)
        return True
    return daten.get("success") is False


class _FehlerSuche(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.gefunden = False
        self._offen: list[tuple[str, bool]] = []
        self._alarm_tiefe = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = {n.lower(): (v or "").strip().lower() for n, v in attrs}
        if werte.get("aria-invalid") == "true":
            self.gefunden = True
        if tag in _VOID:
            return
        alarm = werte.get("role") == "alert"
        self._offen.append((tag, alarm))
        if alarm:
            self._alarm_tiefe += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = {n.lower(): (v or "").strip().lower() for n, v in attrs}
        if werte.get("aria-invalid") == "true":
            self.gefunden = True

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._offen) - 1, -1, -1):
            if self._offen[i][0] == tag:
                for _, alarm in self._offen[i:]:
                    if alarm:
                        self._alarm_tiefe -= 1
                del self._offen[i:]
                return

    def handle_data(self, data: str) -> None:
        if self._alarm_tiefe > 0 and data.strip():
            self.gefunden = True


def _html_fehler(text: str) -> bool:
    suche = _FehlerSuche()
    try:
        suche.feed(text)
        suche.close()
    except Exception:  # defekter Rumpf darf die Bewertung nicht kippen
        pass
    return suche.gefunden


def bewerte_antwort(
    status: int | None, content_type: str, inhalt: bytes
) -> tuple[Ausgang, str | None]:
    if status is None:
        return "fehlgeschlagen", "abgebrochen"
    if status >= 400:
        return "fehlgeschlagen", f"http_{status}"
    art = content_type.split(";", 1)[0].strip().lower()
    text = inhalt[:_MAX_LESEN].decode("utf-8", errors="replace")
    if art == "application/json" or art.endswith("+json"):
        try:
            daten: object = json.loads(text)
        except ValueError:
            daten = None
        if _json_fehler(daten):
            return "fehlgeschlagen", "fehlerliste"
    elif art in ("text/html", "application/xhtml+xml"):
        if _html_fehler(text):
            return "fehlgeschlagen", "fehlerliste"
    return "abgeschickt", None


def _zerlege(host: str) -> tuple[str, int | None]:
    teile = urlsplit("//" + host.strip())
    name = (teile.hostname or "").lower().rstrip(".")
    try:
        port = teile.port
    except ValueError:
        port = None
    return name, port


class AbsendeErkennung:
    def __init__(
        self,
        *,
        formular_host: str,
        portal: str,
        uhr: Callable[[], float] = time.monotonic,
    ) -> None:
        self._uhr = uhr
        self._erlaubt = {_zerlege(formular_host)}
        for h in DIENSTE.get(portal, frozenset()):
            self._erlaubt.add(_zerlege(h))
        self._endpunkt = ENDPUNKTE.get(portal)
        self._scharf_seit: float | None = None
        self._sammelt = False

    @property
    def sammelt(self) -> bool:
        """Eine Absende-Gruppe ist offen: Passende Anfragen gehoeren dazu, bis der Worker sie
        schliesst (`gruppe_schliessen`)."""
        return self._sammelt

    def scharf(self) -> None:
        self._scharf_seit = self._uhr()

    def entschaerfen(self) -> None:
        """Beendet den scharfen Zustand ohne Ergebnis (der Klick fuehrte zu keiner Anfrage). Eine
        offene Gruppe bleibt offen: Sie schliesst nur der Worker (`gruppe_schliessen`, R42)."""
        self._scharf_seit = None

    def gruppe_schliessen(self) -> None:
        """Die Gruppe ist zu (Ruhe, neues Dokument, Eingabe nach einem Fehlschlag); der Worker
        bewertet sie. Erst ein neuer Absende-Klick schaerft wieder."""
        self._sammelt = False
        self._scharf_seit = None

    def _host_passt(self, url: str) -> bool:
        try:
            teile = urlsplit(url)
            name = (teile.hostname or "").lower().rstrip(".")
            port = teile.port or _STANDARD_PORTS.get(teile.scheme.lower())
        except ValueError:
            return False
        for erlaubt_name, erlaubt_port in self._erlaubt:
            if name == erlaubt_name and erlaubt_name:
                if erlaubt_port is None or erlaubt_port == port:
                    return True
        return False

    def geht_ans_formular(self, methode: str, url: str) -> bool:
        """Nicht-GET an den Formular-Host (oder einen Dienst des Portals), ob scharf oder nicht."""
        return methode.upper() not in _LESENDE_METHODEN and self._host_passt(url)

    def geht_an_den_endpunkt(self, methode: str, url: str, art: str = "") -> bool:
        """Nicht-GET an den bekannten Absende-Endpunkt des Portals, ob scharf oder nicht; nur
        Portale mit Endpunkt (arbeitnow), nie Beacons. Fuer den Worker: Das ist Absenden ueber
        einen Knopf, den die Positivliste nicht kennt, also Marke statt Kandidat (R72)."""
        if self._endpunkt is None or ist_beacon(art):
            return False
        return self.geht_ans_formular(methode, url) and self._ist_endpunkt(url)

    def _ist_endpunkt(self, url: str) -> bool:
        if self._endpunkt is None:
            return True
        try:
            pfad = urlsplit(url).path
        except ValueError:
            return False
        return self._endpunkt.fullmatch(pfad) is not None

    def ist_absendeanfrage(self, methode: str, url: str, art: str = "") -> bool:
        """Passende Anfrage nach einem Absende-Klick (binnen SCHARF_S) oder in der offenen
        Gruppe. Die erste eroeffnet die Gruppe; ab dann zaehlt SCHARF_S nicht mehr (R42).
        `art` ist der Ressourcentyp: Beacons (`ping`, `beacon`) zaehlen nie (R58)."""
        if ist_beacon(art):
            return False
        if not self._sammelt:
            if self._scharf_seit is None:
                return False
            if self._uhr() - self._scharf_seit > SCHARF_S:
                self._scharf_seit = None
                return False
        if not self.geht_ans_formular(methode, url) or not self._ist_endpunkt(url):
            return False
        self._scharf_seit = None
        self._sammelt = True
        return True

    def ergebnis(
        self, status: int | None, content_type: str, inhalt: bytes
    ) -> tuple[Ausgang, str | None]:
        return bewerte_antwort(status, content_type, inhalt)
