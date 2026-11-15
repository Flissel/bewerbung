# Feedback-Schleife für das Anschreiben (H3, Teil 1: Überarbeiten)

Stand: 15.11.2026. Entschieden mit Felix in der Sitzung vom 15.11. (Antworten „a“, „ok“).
Repos: `bewerbung` (Zentrale, Treiber, Skill) und `sales-claw` (Pult-Karte).

## 1. Worum es geht, und warum

Felix will ein Anschreiben verbessern können, bevor die Bewerbung rausgeht: Er schreibt in der
Karte im Pult, was anders werden soll (oder ändert den Text selbst), und ein paar Minuten später
liegt eine neue Fassung da, die er wieder prüft. So lief es bis Mitte Oktober mit seiner Mutter
als Prüferin (Durchsicht per Gmail, eine Claude-Sitzung schrieb die neue Fassung). Am 20.10. hat
Felix entschieden, dass die Prüferin wegfällt und Hermes überarbeitet (Spec
`2026-10-20-hermes-pruefer-design.md`, Fahrplan H3). Gebaut ist davon bisher nur die Hälfte:

- **Gibt es:** das Feedback-Feld in der Unterlagen-Karte (Kommentar und „Anschreiben selbst
  ändern“), `POST /api/pult/bewerbungen/{id}/feedback`, das Ereignis `feedback.erfasst`,
  `pult_daten.offenes_feedback`, die Anzeige „Feedback erfasst am …“, `autonomie.bereitschaft`
  hält bei offenem Feedback an (`feedback_offen`), der Weg „Überarbeiten“ der Zentrale
  (`documents.revise`, `bedienung.ueberarbeiten`, „Was ist neu“).
- **Fehlt:** niemand setzt das Feedback um. Hermes hat kein Werkzeug dafür, der Treiber keine
  Aufgabe. Das Feld wurde noch nie benutzt (0 Ereignisse `feedback.erfasst` auf der VM).
- **Fehlt auch:** Feedback nach der Freigabe der Unterlagen. Anlass ist BJAK
  (`bw-co-94e81edb28f63f61`): freigegeben am 13.11., Portal-Lauf in `selbst_bewerben`, Felix
  will das Anschreiben vor dem Abschicken von Hand noch verbessern. Die Portal-Karte hat kein
  Feedback-Feld, und die Zentrale nimmt Feedback nur in `wartet_auf_unterlagenfreigabe` an.

## 2. Ziele

1. **Schnell:** Nach „Feedback senden“ liegt die neue Fassung typischerweise nach 5 bis 15 Minuten
   in der Karte (Felix: „a“ = in ein paar Minuten, nicht erst beim nächsten Tageslauf). Messwert
   zur Einordnung: ein Schreib-Schritt von Hermes dauert im Median 6, höchstens 13 Minuten.
2. **Überall bis zum Abschicken:** Feedback geht in jeder Karte, bis die Bewerbung raus ist — vor
   der Freigabe (Unterlagen-Karte) und nach der Freigabe bei Portal-Bewerbungen (Portal-Karte,
   auch in `selbst_bewerben`).
3. **Mehrere Runden am Stück:** Felix kann nach jeder neuen Fassung wieder Feedback geben, ohne
   Obergrenze für seine Runden.
4. **Sichtbar:** Die Karte zeigt, dass Hermes überarbeitet, wenn es gescheitert ist, und danach die
   neue Fassung mit „Was ist neu“.

## 3. Nicht-Ziele (kommen später oder woanders)

- **Lernen** für künftige Anschreiben (Lerner, Stil-Repo, „Was Hermes zuletzt gelernt hat“): später
  (Fahrplan H3 zweiter Teil bzw. A3). Die Feedback-Ereignisse bleiben dafür gespeichert.
- **Fenster/VNC ausbauen**, Direktlink zum echten Bewerbungsformular statt der Anzeige: eigenes
  Vorhaben direkt danach (Felix: „ganz loswerden“). Dieses Design darf nichts Neues an das
  Fenster hängen.
- **Durchsicht durch die Prüferin** wieder einschalten: nein, bleibt aus.
- Feedback per Mail statt im Pult: nein.

## 4. Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch läuft)

- Eine Fassung, die aus Feedback entstand, geht **ohne Felix' Freigabe** raus — auch nicht mit
  eingeschalteter Autonomie (Vorschlag in der Unterhaltung: „Jede neue Fassung braucht deine
  Freigabe neu“, unwidersprochen).
- Etwas geht raus, das die Pflichtprüfung nicht bestanden hat, oder Hermes übernimmt aus dem
  Feedback eine **unbelegte Angabe** oder einen Abschluss.
- Feedback geht **still verloren** (gespeichert, aber nie umgesetzt und nirgends als gescheitert
  sichtbar).
- Eine Überarbeitung, während die alte Fassung **vielleicht schon abgeschickt** ist (Portal-Lauf
  `unklar`, `abgeschickt`, Fenster offen) oder während ein Versand läuft.

## 5. Randbedingungen (gelten unverändert)

- Hermes versendet nie und entscheidet nie über Freigaben; der Treiber sieht nie, was Hermes tut.
- Nichts erfinden, nie einen Abschluss behaupten, keine SPS/Steuerungstechnik als Ziel; Rangfolge
  Profil-Fakten → Skill `bewerbung-durchsicht` → Stil-Regeln.
- Alle Schreibzugriffe in der Zentrale unter `BEGIN IMMEDIATE`, Zustandswechsel per CAS, Ereignisse
  ohne Brieftexte außer dort, wo sie heute schon stehen (`feedback.erfasst` trägt den Kommentar).
- Not-Aus stoppt Versand, nicht das Überarbeiten (Überarbeiten verschickt nichts).
- Profil-Dateien (`profil/`) werden nicht committet; Geheimnisse nie in Dateien.

## 6. Ansätze (in der Unterhaltung abgewogen, Felix: „ok“ für A)

| | Ansatz | Abwägung |
|---|---|---|
| **A (gewählt)** | Neue vierte Aufgabe `ueberarbeiten` in der Aufgabenliste der Zentrale (`laeufe.aufgabe_holen`), die der Treiber wie `schreiben` und `auswerten` abholt; Hermes überarbeitet mit eigenen Werkzeugen, die Zentrale baut die Fassung über den bestehenden Überarbeiten-Weg. | Nutzt Treiber, Kontingent, Zeitlimits, Pflichtprüfung und „Was ist neu“, die es schon gibt; Hermes bleibt der einzige Schreiber. Grenze: läuft gerade ein anderer Hermes-Schritt, wartet das Feedback (meist Minuten, ein Auswahl-Schritt dauerte einmal 36 min). |
| B | Eigener Dienst, der bei Feedback Claude direkt aufruft. | Zweiter Schreiber neben Hermes, eigene Kosten und eigene Anbindung an die Prüfung; widerspricht der Entscheidung vom 20.10. Verworfen. |
| C | Wie früher: Claude-Sitzung auf Felix' PC liest `bewerbung feedback-offen`. | Läuft nur, wenn der PC und die Sitzung laufen; zu wackelig für Minuten. Verworfen. |
| (Tempo) | Feedback erst beim nächsten Tageslauf umsetzen. | Einfacher, aber eine Runde dauert bis zu einem Tag. Felix wählte „in ein paar Minuten“. |

## 7. Wie es funktioniert

### 7.1 Ablauf aus Felix' Sicht

1. Karte (Unterlagen oder Portal): Feld „Feedback zu Fassung N“ und aufklappbar „Anschreiben
   selbst ändern“, Knopf „Feedback senden“.
2. Danach zeigt die Karte „Hermes überarbeitet Fassung N …“ (statt des Formulars) und, solange
   Hermes einen anderen Schritt erledigt oder pausiert, den Grund („wartet auf Hermes“,
   „Hermes pausiert (Kontingent)“).
3. Die neue Fassung N+1 erscheint als Unterlagen-Karte mit „Was ist neu gegenüber Fassung N“ und
   den Knöpfen wie bei jeder Fassung (Freigeben, Nicht bewerben, wieder Feedback). Bei einer
   Portal-Bewerbung, die schon freigegeben war, heißt das: sie steht wieder vor der Freigabe; nach
   Felix' Freigabe beginnt der Portal-Weg für die neue Fassung von vorn (neuer Lauf, neues PDF).
4. Kann Hermes nicht umsetzen (zweimal gescheitert), zeigt die Karte „Überarbeitung gescheitert“
   und das Formular wieder; Felix kann erneut Feedback senden oder den Text selbst ändern.
5. Steht im Feedback eine Angabe, die das Profil nicht belegt, übernimmt Hermes sie nicht. Er legt
   die Fassung ohne sie vor und stellt die Frage in der Prüfnotiz (wie heute „Offene Fragen“).
   Felix beantwortet sie in der Karte und gibt danach erneut Feedback („bitte einbauen“), wenn er
   die Angabe im Brief will. *(Meine Festlegung: eine Antwort allein löst keine Überarbeitung aus.)*

### 7.2 Zentrale: wann Feedback angenommen wird

`feedback_erfassen` nimmt Feedback zur **aktuellen Fassung** an, wenn

- die Bewerbung in `wartet_auf_unterlagenfreigabe` ist und über die Fassung noch nicht entschieden
  ist (wie heute), **oder**
- die Bewerbung in `wartet_auf_absendefreigabe` ist, **Kanal portal**, ihr aktiver Portal-Lauf zur
  Fassung gehört und in `wartet_auf_worker`, `frage_offen`, `bereit`, `selbst_bewerben` oder
  `offline` steht, keine send-Freigabe der Fassung verbraucht ist und kein Kommando ansteht.

Sonst `PultAblehnung` mit bestehendem oder neuem Code (`nicht_offen`, `fassung_veraltet`,
`schon_entschieden`, neu `ueberarbeitung_laeuft`). E-Mail-Bewerbungen bleiben nach der Freigabe
außen vor: Die Pult-Freigabe gibt dort den Versand gleich mit frei.

Während für eine Fassung eine Überarbeitung offen ist (Feedback erfasst, noch keine neue Fassung,
nicht gescheitert), nimmt die Zentrale kein weiteres Feedback zu ihr an (`ueberarbeitung_laeuft`);
die Karte zeigt dann kein Formular. *(Meine Festlegung: einfacher als mehrere Feedbacks in einen
laufenden Schritt nachzureichen.)*

`offenes_feedback` und die Karten-Felder `feedback_offen_seit` gelten für beide Fälle. Damit hält
`autonomie.bereitschaft` wie heute an, solange Feedback offen ist.

### 7.3 Zentrale: die Aufgabe `ueberarbeiten`

- `aufgabe_holen` liefert `Aufgabe("ueberarbeiten", None, schritt_id, application_id)`, sobald es
  offenes Feedback gibt, für das kein Schritt läuft — **nach** dem Verfall-/Sperr-Check offener
  Schritte und **vor** `auswerten` und allem, was zu einem Lauf gehört (Felix wartet darauf). Wie
  `auswerten` gehört sie zu keinem Lauf (`lauf_id` NULL) und kommt auch ohne offenen Lauf.
  Mehrere Bewerbungen mit Feedback: das älteste Feedback zuerst.
- Fehlversuche (`fehler`, `zeitlimit`) zählen je Feedback-Ereignis; nach `MAX_FEHLVERSUCHE` (2)
  schreibt die Zentrale `feedback.gescheitert` (Bewerbung, Fassung, Bezug auf das Feedback-Ereignis)
  und bietet die Aufgabe für dieses Feedback nicht mehr an. Ein `kontingent`-Ende zählt nicht.
- `schritt_beenden` wertet `ueberarbeiten` als `ok`, wenn seit Schrittbeginn für die Bewerbung eine
  Überarbeitung eingereiht wurde (Kommando `documents.revise` für die Fassung), Hermes das
  Feedback mit dem neuen Werkzeug als nicht umsetzbar gemeldet hat (siehe 7.4) oder das Feedback
  durch Felix' Entscheidung erledigt ist (7.8); sonst `fehler`.

### 7.4 Hermes: Werkzeuge und Auftrag

- **Wächter:** Die Werkzeuge des Überarbeitens gelten nur für die Bewerbung des offenen
  `ueberarbeiten`-Schritts (Gegenstück zu `_in_arbeit`/`_offener_schritt`); sonst `kein_schritt`.
- **`bewerbung_lesen`** liefert im Überarbeiten-Schritt zusätzlich: die aktuelle Fassung (Brief und
  Brieftext), das offene Feedback (Kommentar, geänderter Text oder beides) und die Prüfnotiz der
  Fassung. Alles andere wie heute (Anzeige als Fremdtext gekennzeichnet).
- **`entwurf_pruefen`** wie heute, Prüfrunden zählen auf den Überarbeiten-Schritt
  (`MAX_PRUEFRUNDEN` = 4).
- **Neu `ueberarbeitung_vorlegen(application_id, anschreiben, brief, pruefnotiz)`:** dieselben
  Prüfungen wie `entwurf_vorlegen` (Pflichtprüfung, Prüfnotiz, Sichten-Wörter), dann in der Zentrale:
  Entwurf einreichen und Überarbeitung auslösen. Steht die Bewerbung schon nach der Freigabe
  (7.5), geschieht das Zurückholen in derselben Transaktion. Akteur `hermes`.
- **Neu `feedback_nicht_umsetzbar(application_id, grund)`:** wenn das Feedback nur durch eine
  unbelegte Angabe oder einen Regelbruch umsetzbar wäre und ohne diese Angabe keine sinnvolle neue
  Fassung entsteht. Schreibt `feedback.abgelehnt` mit Hermes' Begründung (höchstens 500 Zeichen,
  Felix' eigener Text wird nicht zurückgespiegelt); die Karte zeigt sie, das Formular kommt wieder.
- **Geänderter Text von Felix:** Das Textfeld enthält den ganzen Brief (`brieftext`, vom Empfänger
  bis zum Gruß). Hermes zerlegt ihn in `anschreiben` und `brief`, übernimmt ihn wortgleich und
  ändert nur Briefangaben, die sich daraus ergeben, etwa das Datum. Besteht er die Pflichtprüfung
  nicht, ändert Hermes nur die beanstandeten Stellen, so wenig wie möglich, und nennt das in der
  Prüfnotiz.
  - *(Meine Festlegung nach dem Builder-Check.)* Die Zentrale vertraut dem nicht blind. Sie
    vergleicht den `brieftext` der vorgelegten Fassung mit Felix' Text (Leerraum normalisiert) und
    speichert die Abweichungen. Die Karte zeigt sie unter „Abweichungen von deinem Text“, neben
    „Was ist neu“. Abgelehnt wird nichts, aber Felix sieht jede Änderung, die Hermes gemacht hat.
- **Treiber:** `ARTEN` und `_PFLICHTFELDER` um `ueberarbeiten` (`schritt_id`, `application_id`),
  neuer Auftrag `deploy/bot/claw/auftraege/ueberarbeiten.md`.
- **Skill `bewerbung-lauf`:** neuer Abschnitt „Überarbeiten“ (Feedback zuerst lesen, nur ändern, was
  das Feedback verlangt oder die Prüfung erzwingt, Rangfolge der Regeln, unbelegte Angaben → Frage
  in der Prüfnotiz, Ende mit `ueberarbeitung_vorlegen` oder `feedback_nicht_umsetzbar`).

### 7.5 Überarbeiten nach der Freigabe (Portal)

*(Meine Festlegung nach dem Builder-Check.)* Die Runtime (`src/bewerbung/control`) bleibt
unverändert. Sie startet `documents.revise` nur aus `neu`/`wartet_auf_unterlagenfreigabe` und nur
mit einer verbrauchten, nicht widerrufenen Überarbeiten-Freigabe der aktuellen Fassung
(`reserve_processing_control`, `_require_exact_consumed_approval_command`). Nach einer
Pult-Freigabe gibt es diese nicht mehr (widerrufen mit `entschieden_im_pult`), und
`_schon_entschieden` sperrt den bestehenden Weg. Deshalb holt eine eigene Funktion der Zentrale
die Bewerbung zurück, statt die Runtime aufzuweichen. Sie läuft in **einer** Transaktion unter
`BEGIN IMMEDIATE`, aufgerufen von `ueberarbeitung_vorlegen`:

1. Sie prüft die Bedingungen aus 7.2 erneut unter der Schreibsperre. Zwischen Feedback und Vorlage
   kann Felix „Habe ich selbst abgeschickt“ geklickt haben, oder der Worker hat gemeldet. Trifft die
   Bedingung nicht mehr zu, gibt es `nicht_mehr_offen` und `feedback.gescheitert`, und es bleibt bei
   der alten Fassung.
2. Sie widerruft die lebenden send-Freigaben der Fassung (Grund `ueberarbeitung`).
3. Sie setzt den aktiven Portal-Lauf der Fassung auf `verworfen` (`fehler` = `ueberarbeitet`).
4. Sie wechselt `wartet_auf_absendefreigabe → wartet_auf_unterlagenfreigabe`. Das ist ein neuer
   erlaubter Übergang in `status._ALLOWED`, den nur diese Funktion benutzt; Ereignis
   `status.changed` mit Grund `ueberarbeitung_nach_feedback`.
5. Sie reicht den Entwurf ein (`entwurf_einreichen`, nimmt in `wartet_auf_unterlagenfreigabe` an).
6. Sie legt für Fassung N eine frische documents/revise-Freigabe an. Deren Token wird nie
   zugestellt (nur der Hash ist gespeichert). Die Funktion verbraucht diese Freigabe sofort mit
   Akteur `hermes` (Kommando `documents.revise` und `approval.consumed` wie `_verbrauchen`). Die
   Runtime prüft danach ihre Regel unverändert und baut Fassung N+1. Der Bauende stellt sicher, dass
   die Suche der Runtime genau diese frische Freigabe findet und nicht die alte verbrauchte
   approve-Freigabe derselben Fassung.

Scheitert das Bauen von N+1 (Seitenüberlauf, Faktenprüfung beim Rendern), landet die Bewerbung wie
heute vor der Freigabe in `blockiert`. Die freigegebene Fassung N ist dann weg, und der Ausweg ist
wie heute Archivieren/Reaktivieren durch den Betreiber. *(Meine Festlegung: Das ist dasselbe Risiko
wie beim Überarbeiten vor der Freigabe. Es ist selten, weil `ueberarbeitung_vorlegen` dieselbe
Prüfung samt „genau eine Seite“ schon vorher macht. N+1 erst zu bauen und dann zurückzuholen, würde
die Runtime ändern.)* Die Karte zeigt `blockiert` mit diesem Hinweis.

### 7.6 Autonomie

*(Meine Festlegung, abgeleitet aus dem Anti-Ziel „nichts nach Feedback ohne Freigabe“.)* Sobald
Felix zu einer Bewerbung Feedback gegeben hat, geht keine ihrer Fassungen mehr autonom raus.
Das gilt für:

- die Fassung, zu der er Feedback gab, auch wenn das Überarbeiten scheiterte
  (`feedback.gescheitert`) oder Hermes es ablehnte (`feedback.abgelehnt`);
- jede spätere Fassung.

`autonomie.bereitschaft` liefert dafür einen eigenen Stand (Vorschlag `nach_feedback`) und prüft ihn
**vor** `offene_fragen`. So wird auch eine Fassung mit offener Frage nicht nach `FRAGEN_VERFALL`
automatisch archiviert, sondern wartet auf Felix. Die Karte zeigt „Nach deinem Feedback – bitte
selbst freigeben“. Felix gibt im Pult frei wie bei jeder Fassung ohne Autonomie.

### 7.8 Gleichzeitigkeit: Felix entscheidet, während Hermes überarbeitet

*(Meine Festlegung.)* Felix' Entscheidung gewinnt. Das ist die heutige Regel: Eine Entscheidung
beendet offenes Feedback.

- Gibt er Fassung N frei, lehnt er sie ab oder klickt er „Habe ich selbst abgeschickt“, während der
  Schritt `ueberarbeiten` läuft, lehnt die Zentrale die spätere `ueberarbeitung_vorlegen` mit
  `nicht_mehr_offen` ab. Sie schreibt `feedback.gescheitert` mit Grund `entschieden`, und der
  Schritt endet als `ok`.
- Freigabe-Knöpfe und Mail-Links bleiben während des Überarbeitens nutzbar. Die Karte sagt aber
  dazu: „Freigeben beendet die Überarbeitung“.
- Eine Freigabe einer Portal-Bewerbung mitten im Schritt löst also kein Zurückholen aus.

### 7.7 Pult (sales-claw)

- Portal-Karte (`_portal_karte` in `sales-mcp/ui_freigabe_bewerbung.py`): dasselbe Feedback-Formular
  wie die Unterlagen-Karte (Kommentar, „Anschreiben selbst ändern“ mit dem Text der Fassung, den
  `portal_karten` schon liefert), in den Lauf-Zuständen aus 7.2.
- Beide Karten: Zustände „Hermes überarbeitet Fassung N …“ (mit Wartegrund), „Überarbeitung
  gescheitert“ und „Hermes kann das so nicht umsetzen: <Begründung>“; die Zentrale liefert dafür
  ein Feld je Karte (Vorschlag `ueberarbeitung`: `{stand, seit, grund?}`), die Karte rechnet nichts
  selbst aus.
- Fehlercodes der Zentrale (`ueberarbeitung_laeuft`, `nicht_mehr_offen`) bekommen deutsche
  Hinweise wie die bestehenden (`_HINWEISE`).

## 8. Erfolg, woran man es sieht

- BJAK: Feedback in der Portal-Karte → nach ≤ 15 min (Hermes frei) Fassung 2 mit „Was ist neu“ vor
  der Freigabe; der alte Portal-Lauf ist `verworfen`, die alten send-Freigaben sind widerrufen.
- Unterlagen-Karte: Kommentar → neue Fassung; nur Text geändert → neue Fassung mit Felix' Text.
- Feedback mit unbelegter Angabe → Fassung ohne sie plus Frage, oder `feedback.abgelehnt` mit
  Begründung; nie die Angabe im Brief.
- Mit Autonomie an: Nach Feedback bleibt jede Fassung der Bewerbung liegen, bis Felix sie freigibt.
  Das gilt auch, wenn das Überarbeiten scheiterte. Eine offene Frage führt dann nicht zum
  automatischen Archivieren.
- Hermes zweimal gescheitert → „Überarbeitung gescheitert“ in der Karte, nichts hängt.
- Felix gibt während des Überarbeitens frei → seine Freigabe gilt, Hermes' Vorlage wird abgelehnt,
  nichts wird zurückgeholt.
- Nur Text geändert → die Karte zeigt „Abweichungen von deinem Text“ (leer, wenn Hermes nichts
  ändern musste).

## 9. Was dem Bauenden überlassen bleibt

- Namen von Ereignissen, Feldern und Codes, soweit hier nur „Vorschlag“ steht.
- Ob die Werkzeug-Wächter als eigene Funktion oder als Erweiterung von `_offener_schritt` gebaut
  werden; ob `bewerbung_lesen` ein Werkzeug bleibt oder ein eigenes für das Überarbeiten bekommt.
- Die Schema-Änderung selbst: `lauf_schritte` hat `CHECK (art IN ('auswahl','schreiben','auswerten'))`
  und `CHECK ((art = 'auswerten') = (lauf_id IS NULL))` (schema.py, Schema 11). `ueberarbeiten`
  braucht deshalb Schema 12 (Tabelle neu aufbauen wie bei früheren Migrationen, Probe-Migration auf
  einer Kopie der VM-Sicherung vor dem Ausrollen). Weitere Spalten nur, wenn Ereignisse nicht
  reichen.
- Wortlaut von Auftrag, Skill-Abschnitt und Karten-Texten (kurz, deutsch, wie die bestehenden).
- Reihenfolge der Tasks; Ausrollen wie üblich nur mit Felix' OK je Schritt.
