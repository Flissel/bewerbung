# Bewerbungs-Automation — Design

Datum: 2026-08-03
Status: Entwurf zur Abnahme

## Ziel

Wöchentlich passende Stellen finden, pro Stelle ein belegtes Anschreiben erzeugen und
nach Einzelfreigabe versenden. Fakten kommen aus einem Master-Profil, Belege aus dem
secondbrain-Vault. Kein Schritt sendet ohne ausdrückliche Zustimmung.

## Entscheidungen (vom Nutzer bestätigt)

| Frage | Entscheidung |
|---|---|
| Umfang | Stellen finden, Unterlagen erzeugen, Versand |
| Zielrollen | aus dem secondbrain-Profil abgeleitet, nicht fest verdrahtet |
| CV-Fakten | aus vorhandenen CV-Dateien extrahiert |
| Ansatz | Hybrid: täglicher Fetch in Code, wöchentliche Claude-Session fürs Urteil |
| LinkedIn/StepStone | kein Scraping — Nutzer wirft Links manuell in eine Inbox-Datei |
| Freigabe | jede Bewerbung wird einzeln bestätigt |
| Takt | wöchentlicher Batch |

## Architektur

### Ablageorte

- `C:\Users\User\Documents\Code\bewerbung` — Code und Zustand. Lokal, kein GitHub-Remote,
  weil Adresse, Telefonnummer und Geburtsdatum enthalten sind.
- `C:\Users\User\Desktop\Bewerbung\<YYYY-MM-DD>_<Firma>_<Rolle>\` — erzeugte Unterlagen.
  Führt das bestehende Muster fort (Argon, Preisenergie).
- `C:\Users\User\Desktop\secondbrain` — nur lesend. Liefert Profiltext und
  Erkenntnis-Notizen als Belege.
- `C:\Users\User\Desktop\Bewerbung\Lebens\` — bestehende Zeugnisse, werden als Anhänge referenziert.

### Bausteine

**1. Master-Profil (`profile/master.yaml`)**

Einzige Quelle für harte Fakten. Erzeugt einmalig aus:
- `Desktop/Bewerbung/Felix_Baumann_AI_Developer_CV_EN.pdf` (Stand 2026-07-02)
- `Desktop/Lebenslauf_Felix_Baumann_22_02_2026.pdf`
- `secondbrain/50_Personal/Profil.md`

Inhalt: Kontaktdaten, Ausbildungsstationen mit Zeiträumen, Berufsausbildung,
Skills, Projekte mit GitHub-Links und Kurzbeschreibung, Sprachniveaus,
Dateipfade der Zeugnisse, Stimme/Tonalität für Entwürfe.

Wird vom Nutzer gegengelesen, bevor irgendetwas generiert wird.

**Invariante:** Eine Aussage darf nur in ein Anschreiben, wenn sie sich auf ein Feld im
Master-Profil oder eine benannte Vault-Notiz zurückführen lässt. Nicht Belegbares wird
gestrichen, nicht weichgespült.

**2. Fetcher (`fetch/`)**

Ein Modul pro Quelle, jedes gibt normalisierte `Job`-Datensätze zurück:

```
id            sha256(firma + titel + url), gekürzt
source        arbeitsagentur | remoteok | wwr | careers | inbox
company       str
title         str
location      str
remote        bool
url           str
posted_at     date | None
description   str (Rohtext)
fetched_at    datetime
```

Quellen:
- `arbeitsagentur.py` — REST-API `rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs`,
  Header `X-API-Key: jobboerse-jobsuche`. Öffentlich, ohne Registrierung. Verifiziert am 2026-08-03.
  Suchprofile (Begriff, Ort, Umkreis) in `config/searches.yaml`.
  Die Trefferliste enthält **keine** Stellenbeschreibung; die kommt aus
  `pc/v4/jobdetails/{base64(refnr)}`, Feld `stellenangebotsBeschreibung` (Markdown).
  Also ein Detail-Aufruf je Treffer, der den Vorfilter überlebt.
- `remoteok.py` — `https://remoteok.com/api`, braucht einen User-Agent-Header.
  Element 0 der Antwort ist ein ToS-Hinweis, kein Job, und wird übersprungen.
- `wwr.py` — RSS `weworkremotely.com/categories/remote-programming-jobs.rss`.
  `<title>` hat das Format `Firma: Position` und wird am ersten Doppelpunkt getrennt.
  Parsing mit `defusedxml`, nicht mit der Standardbibliothek.
- `careers.py` — Liste von Wunschfirmen mit je einem CSS-Selektor in `config/companies.yaml`.
- `inbox.py` — liest `inbox.md`, eine Datei mit einer URL pro Zeile. Der Nutzer trägt dort
  LinkedIn- und StepStone-Stellen manuell ein. Der Fetcher holt nur den Seitentext der
  genannten URL. Kein Login, keine Suche, kein Scraping von Listen.

Dedupliziert über `id` gegen `state/jobs.jsonl` (append-only).

**Kein Scraping von LinkedIn/StepStone/Indeed.** Deren AGB verbieten es und die
Sperr-Wahrscheinlichkeit für den echten Account ist real. Der Inbox-Weg ist der Ersatz.

**3. Vorfilter (`filter.py`)**

Deterministische Ausschlüsse, bevor Modellkontext verbraucht wird:
Umkreis überschritten, Sprache passt nicht, Mindest-Berufsjahre über Schwelle,
Firma steht auf der Sperrliste, oder bereits in `applications.jsonl` innerhalb von 90 Tagen.

**4. Ranking (in der Session, nicht in Code)**

Liest neue Jobs, Master-Profil und passende Vault-Notizen. Vergibt pro Stelle einen
Fit-Wert 0–100 mit einem Satz Begründung und benennt die Belege, die im Anschreiben
tragen würden. Ergebnis nach `state/ranked.jsonl`.

Bewusst kein Code: das ist eine Urteilsfrage, keine Regel.

**5. Generator**

Pro ausgewählter Stelle:
- **Anschreiben** in der Sprache der Anzeige. Tonalität aus `50_Personal/Profil.md`:
  kurze Sätze, konkrete Zahlen, keine Buzzwords, keine Emojis. Jede fachliche Behauptung
  trägt intern einen Verweis auf ihr Beleg-Feld.
- **Lebenslauf** — v1: feste, gute Fassung je Sprache aus dem Master-Profil.
- **Rendering** docx → PDF über Word-COM (PowerShell). LibreOffice ist auf der Maschine
  nicht installiert, Word ist vorhanden (`Office16/WINWORD.EXE`, verifiziert am 2026-08-03).
- Ausgabe in den Firmenordner, plus Kopien der relevanten Zeugnisse aus `Bewerbung/Lebens/`.

**6. Beleg-Prüfung (`verify.py`)**

Läuft nach jeder Generierung, vor der Vorlage zur Freigabe. Prüft, dass jede im
Anschreiben genannte Zahl, Firma, Technologie und Jahresangabe im Master-Profil vorkommt.
Treffer ohne Deckung blockieren die Bewerbung und werden dem Nutzer gemeldet.

Das ist der eigentliche Test des Generators — ein Sprachmodell-Output lässt sich nicht
sinnvoll per Unit-Test festnageln, eine Faktendeckung schon.

**7. Freigabe und Versand**

Pro Bewerbung wird vorgelegt: Firma, Rolle, Fit-Wert mit Begründung, das vollständige
Anschreiben, die Liste der Anhänge, die Empfängeradresse. Der Nutzer antwortet
freigeben / verwerfen / ändern.

Erst nach Freigabe wird eine fertige `.eml`-Datei in den Firmenordner geschrieben:
Empfänger, Betreff, Anschreiben im Text und alle PDFs als echte Anhänge. Ein Doppelklick
öffnet sie als vollständigen Entwurf in Outlook, das Absenden ist ein Klick beim Nutzer.

Begründung gegen den Gmail-Connector: dessen `create_draft` kann laut eigener
Dokumentation keine Anhänge setzen ("Creating drafts with attachments is not supported
yet", geprüft am 2026-08-03). Eine Bewerbung ohne Anhänge ist keine Bewerbung. Der
`.eml`-Weg braucht außerdem keine Zugangsdaten, funktioniert mit GMX wie mit Gmail und
hält die Daten auf der Maschine. Outlook ist installiert und `.eml` ist damit verknüpft
(verifiziert am 2026-08-03).

**8. Tracking (`state/applications.jsonl`)**

Felder: `job_id`, `firma`, `rolle`, `kanal`, `versendet_am`, `status`, `follow_up_am`, `notiz`.
Verhindert Doppelbewerbungen und speist den Vorfilter. Nicht ursprünglich angefragt,
aber ohne diesen Datensatz kann das System Doppelungen nicht erkennen.

## Fehlerbehandlung

- Eine ausgefallene Quelle wird als Fehler im Wochenreport genannt, nicht als
  „0 neue Treffer" verbucht. Ein Erfolgssignal, das nicht scheitern kann, verbirgt den Absturz.
- Der Fetcher bricht bei einer kaputten Quelle nicht ab, die übrigen laufen weiter.
- Schlägt die Beleg-Prüfung an, wird die Bewerbung nicht vorgelegt, sondern der
  ungedeckte Satz gemeldet.
- Ist eine Zeugnis-Datei am erwarteten Pfad nicht auffindbar, bricht die Generierung
  für diese Bewerbung ab statt sie ohne Anhang zu erzeugen.

## Tests

- Fetcher gegen gespeicherte Antwort-Fixtures, keine Live-Aufrufe im Testlauf.
- Normalisierung und Dedup als Unit-Tests, inklusive Fall „gleiche Stelle aus zwei Quellen".
- Vorfilter-Regeln als Tabellen-Tests.
- `verify.py` mit je einem gedeckten und einem ungedeckten Beispieltext.
- Word-Konvertierung als ein Rauchtest, der ein Beispiel-docx tatsächlich nach PDF wandelt.

## Umfang v1 und was bewusst wartet

**In v1 enthalten:** Fetcher für Arbeitsagentur, Remote-Boards, Firmenseiten und Inbox;
Master-Profil; Vorfilter; Ranking; Anschreiben-Generierung mit Beleg-Prüfung; PDF-Rendering;
Einzelfreigabe mit Gmail-Entwurf; Tracking.

**Verschoben auf v2, mit Begründung:**
- *Automatisches Ausfüllen von Online-Formularen.* War im ursprünglichen Wunsch enthalten.
  Jedes Portal braucht eigene Arbeit, die sich nicht wiederverwenden lässt. E-Mail deckt
  den größten Teil der Arbeitsagentur- und Firmenseiten-Stellen ab. Nachrüsten, sobald
  klar ist, welche Portale tatsächlich häufig vorkommen.
- *Pro Stelle zugeschnittener Lebenslauf* (Projektauswahl nach Anzeige). Erst sinnvoll,
  wenn das Master-Profil im Alltag stabil ist.
- *Follow-up-Automatik.* v1 zeigt fällige Nachfassungen nur im Wochenreport an.

## Offene Punkte

- Absenderadresse: der CV nennt eine private E-Mail-Adresse, das Konto hier ist
  `unit-y-ai@gmx.de`. Vor dem ersten Versand festlegen, welche gilt.
- Suchprofile in `config/searches.yaml`: welche Begriffe, welcher Umkreis um München,
  Remote ja/nein — beim ersten Lauf gemeinsam festlegen.
- Wunschfirmen-Liste für `config/companies.yaml` ist noch leer.
