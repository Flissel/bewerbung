# Portal-Container: was offen blieb

Stand 2026-08-05, nach Abschluss von `feat/portal-container` (28 Commits, 495 Tests).
Ergänzt [den Entwurf](2026-08-05-openclaw-portale-design.md) um das, was die
Schlussprüfung über den ganzen Branch gefunden hat.

## Der Kernbefund

**Der Container hat keinen Worker.** Von fünfzehn Gliedern des Portalwegs haben
dreizehn keinen Aufrufer im Produktionscode:

| Glied | Aufrufer |
|---|---|
| `cmd_portal_paket` → `schnuere_auftrag` | ja |
| `cmd_portal_import` → `uebernimm_laeufe` | ja |
| `lies_auftrag`, `finde_formular`, `pruefe_hindernisse`, `felder_aus_html`, `zuordne`, `fuellplan`, `fuelle_seite`, `mach_beleg`, `baue_nachricht`, `sende_anfrage`, `lies_entscheidung`, `neuer_lauf`, `append_lauf`, `sende_ab` | **nein** |

Konkret heißt das: `append_lauf` wird nirgends aufgerufen, also schreibt nichts
jemals `laeufe.jsonl`. Der Status `wartet_auf_freigabe` wird nur verglichen, nie
gesetzt. Playwright wird im ganzen Baum nicht importiert. `mach_beleg` hat weder
Aufrufer noch Test.

Was existiert, ist eine Bibliothek einzeln geprüfter Bausteine plus zwei
CLI-Unterbefehle. Das ist ein brauchbarer Stand — aber es ist nicht das System,
das der Entwurf beschreibt, und die Selbstdurchsicht des Plans hakte die
Abschnitte 4 und 5.1 zu Unrecht als abgedeckt ab.

## Verbindlich, bevor der Container das erste Mal arbeitet

Diese fünf Punkte sind keine Verbesserungsvorschläge. Sie sind Zusagen des
Entwurfs, die heute nicht eingelöst sind.

### 1. Die Freigabe ist an keinen Lauf gebunden

Abschnitt 7 des Entwurfs verlangt, dass die Nachricht den Token trägt und die
Prüfung `lauf_id` **und** Token verlangt. Tatsächlich enthält `baue_nachricht`
die `lauf_id`, aber bewusst **nicht** den Token, und `lies_entscheidung` liefert
nur `True`/`False`/`None` — sie liest weder Token noch Kennung aus der Antwort.

Zwei Folgen: Der Mensch kann den Token nie nennen, also müsste die Schleife ihn
selbst aus `laeufe.jsonl` holen — dann vergleicht `pruefe_token` den Wert mit
sich selbst und sagt nichts mehr aus. Und ein blankes „ja" bei **zwei** wartenden
Läufen lässt sich keinem davon zuordnen. Genau der Fehler, gegen den `lauf.py`
im Kopfkommentar antritt.

Die Schleife muss die Antwort an einen Lauf binden — etwa über eine Kennung in
der Antwort oder über Telegrams Antwortbezug auf die ursprüngliche Nachricht.

### 2. Detektor und Füller sehen unterschiedliche Felder

`_ist_formular` liest `felder_aus_html(html, nur_in_form=True)`, also bewusst nur
innerhalb eines `<form>`. Jeder Füllpfad nimmt die Voreinstellung und liest das
**ganze Dokument**. Ein Aufrufer trägt damit Werte in Felder ein, die der
Detektor ausdrücklich ausgeschlossen hat: Newsletter-Box, Suchfeld,
Kopfzeilenformular. Sichtbar in der Feldtabelle, aber nicht fail-closed.

### 3. Quadratischer Regex auf ungekappten Fremdseiten

Gemessen an `_SCRIPT_ODER_STYLE` in `browser.py`: 35 KB → 0,34 s, 70 KB → 1,37 s,
140 KB → 5,55 s, 280 KB → 22,2 s. Sauber quadratisch; 1 MB liegt bei rund fünf
Minuten. `finde_formular` liest `antwort.text` ohne Größenlimit, und
`pruefe_hindernisse` bekommt später `page.content()` in beliebiger Größe. Eine
präparierte Seite legt den Lauf damit still.

### 4. `_formular_ziel` ist keine Hostquelle

`sende_ab` verlangt einen Hostnamen. `_formular_ziel` liefert eine
**Anzeigeform**: mit Port, IPv6 in Klammern, gegebenenfalls mittig ellipsiert.
Wer den erwarteten Host daraus ableitet, bekommt bei Port oder IPv6 immer eine
Ablehnung. Fail-closed, aber die naheliegende Verdrahtung ist die falsche. Der
Aufrufer muss `urlparse(url).hostname` selbst bilden.

### 5. Playwright ist nicht gepinnt

`playwright>=1.47` gegen ein Basisabbild mit den Browsern für `v1.47.0`. Ein
frischer Bau zieht eine neuere Version, deren Browser-Revisionen nicht im Abbild
liegen. Das ist kein Risiko, sondern ein terminierter Fehlschlag — und das
Erste, woran die dokumentierte `docker exec`-Zeile für das Browserprofil
scheitern würde.

## Weitere Auflagen

- **Keine Fehlerberichterstattung mit Frame-Locals.** Der Telegram-Bot-Token
  steht als Funktionsparameter in `exc.__traceback__.tb_frame.f_locals`. In
  Python nicht vermeidbar; jeder Dienst, der Locals miterfasst (Sentry mit
  `with_locals`, `TracebackException(capture_locals=True)`), leitet ihn aus.
- **Nur die URL aus `finde_formular` durchreichen**, nie eine rohe Stellen-URL.
  `finde_formular` liefert `str(antwort.url)`, also von httpx normalisiert. Das
  entschärft zwei Angriffe: Ein Rückstrich in
  `https://angreifer.example\@boards.greenhouse.io/` wird von Python und vom
  Browser unterschiedlich gelesen, und IDN-Homographen werden zu sichtbarem
  Punycode. Heute nur dokumentiert, nicht erzwungen.
- **`openclaw.json` ist nicht ausgeliefert.** Das Dockerfile kopiert sie nicht,
  `compose.yml` mountet sie nicht, kein Dienst lädt sie. Die Werkzeugbeschränkung
  — laut Entwurf die einzige Grenze, auf die man sich stützen kann, weil die
  Sandbox nachweislich nicht schützt — ist heute nirgends in Kraft.

## Zurückgestellte Kleinigkeiten

Alle fail-closed oder laut scheiternd, keine blockiert:

- `SKILL.md` zeigt `portal-paket` ohne fünf der sieben Pflichtoptionen (Exit 2).
- Zwei rohe `TypeError` entkommen `cmd_portal_import`, wenn eine handgepflegte
  `laeufe.jsonl` ein Array oder Objekt führt, wo eine Zeichenkette stehen muss.
- Eine kaputte JSON-Zeile eines abgeschickten Laufs wird still übersprungen und
  von der Verlustzählung nicht erfasst.
- Portunterschied passiert die Hostbindung (bewusst nur Hostname verglichen).
- Die harte Sperre in `fuellplan` hängt am Label; ein umschließendes `<label>`
  ohne `for=` liefert einen leeren Label-Text. Praktisch folgenlos, weil ein
  solches Feld auch keine Zuordnung bekommt und über `unbekannt` in den offenen
  Pflichtfeldern landet.
- `felder_aus_html` ruft kein `close()`; bei abgeschnittenem Markup kann in einer
  von vier geprüften Formen die Anmeldewand-Erkennung ausfallen.

## Was hält

Nachgeprüft in der Schlussprüfung, soweit ohne Orchestrierung möglich:

- **Seiteninhalt und Werkzeugzugriff sind getrennt.** `zuordne` ist die einzige
  Modellstelle, ohne Werkzeuge, und validiert gegen eine feste Liste.
- **Es wird nie ohne passende Freigabe abgeschickt.** `knopf.click()` in
  `sende_ab` ist der einzige Klick im ganzen Baum; davor liegen Status, Token und
  Hostbindung, alle drei vor jedem Zugriff auf die Seite.
- **Schützenswerte Felder werden nie befüllt** — mit der Label-Einschränkung oben.
