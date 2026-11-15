# Nachtrag zur Portal-Abgabe: Fenster auch bei „Selbst bewerben“

**Stand:** 14.11.2026, freigegeben von Felix am 14.11.2026.
**Basis:** `docs/superpowers/specs/2026-11-09-portal-abgabe-design.md` (freigegeben 09.11.2026). Alles, was hier nicht steht, gilt dort unverändert.

## 1. Anlass und Entscheidung

Am 13.11. kam der Bot bei BJAK (arbeitnow) nicht bis zum Formular: Vor dem Formular stand ein CAPTCHA. Die Karte ging auf „Selbst bewerben“, ohne Fenster. Am 14.11. klickte Felix dort „Abgeschickt“ in der Annahme, das schicke ab; der Knopf heißt aber nur „ich habe mich selbst beworben“. Der Vermerk ist zurückgenommen.

Felix hat am 14.11. im Chat entschieden:
- Das Fenster gibt es auch aus „Selbst bewerben“, wenn der Bot das Formular nicht fand (CAPTCHA, Anmeldung oder Ähnliches davor).
- Ablauf: Das Fenster öffnet die Seite. Felix löst CAPTCHA oder Anmeldung. Dann klickt er in der Karte „Jetzt ausfüllen“, der Bot füllt das Formular samt PDF aus und fasst die Seite danach nicht mehr an. Felix prüft und schickt selbst ab.
- Der Knopf „Abgeschickt“ in „Selbst bewerben“ heißt künftig „Habe ich selbst abgeschickt“ und sagt deutlich, dass der Bot dort nichts abschickt.
- Echte Bot-Sperren bleiben ohne Fenster.

## 2. Was sich gegenüber der Spec ändert

| Stelle | bisher | neu |
|---|---|---|
| §8 „Formular nicht gefunden“ | „Selbst bewerben“ (PDF + Link) | „Selbst bewerben“ (PDF + Link) **oder** „Im Fenster selbst bewerben“ |
| §13 Nr. 9 | Nach der Übergabe rührt der Bot die Seite nicht mehr an. | Gilt weiter, mit einer Ausnahme im Selbst-Fenster: Auf Felix' ausdrücklichen Klick „Jetzt ausfüllen“ füllt der Bot **einmal** aus. Währenddessen ist Felix' Absenden gesperrt wie beim normalen Füllen. Danach rührt er die Seite nicht mehr an. |
| §5 Schritt 6 | „Danach meldet Felix ‚Abgeschickt‘.“ | Der Knopf heißt „Habe ich selbst abgeschickt“ und braucht einen Bestätigungshaken. |

Unverändert und bindend: §8 „Sperre beim Laden → kein zweiter Versuch mit anderen Mitteln“; keine CAPTCHA-Lösung durch den Bot, keine Tarnung; der Bot tippt keine Passwörter und legt keine Konten an; das AGB-Häkchen setzt er nie; einen Absenden-Knopf klickt er nie; ein Lauf zur Zeit im Fenster (§13 Nr. 6); der Fenster-Knopf nur auf breiten Bildschirmen, übersteuerbar (§13 Nr. 7); Not-Aus an heißt kein Fenster; 15 Minuten ohne Eingabe beenden die Sitzung (§13 Nr. 10).

## 3. Wann es das Selbst-Fenster gibt

Nur wenn der Bot beim Vorbereiten das Formular nicht fand (`formular_nicht_gefunden`), gleich welches Hindernis er dabei sah. Nicht bei:
- Sperre beim Laden (403/429 ohne Formular, `sperre_beim_laden`) — Bot-Block, §8;
- Anzeige offline, Ladefehler, Absturz beim Vorbereiten;
- „Selbst bewerben“, das Felix selbst aus „Bereit“ gewählt hat (dort gibt es das normale Fenster).

Die Zentrale merkt sich dazu den Grund der Meldung `selbst_bewerben` und prüft ihn selbst; die Oberfläche zeigt den Knopf nur, wenn die Zentrale es erlaubt. Für Läufe von vor diesem Nachtrag (BJAK) liest die Zentrale den Grund aus der gespeicherten Meldung des Workers nach.

## 4. Ablauf

1. **Anfordern.** Felix klickt „Im Fenster selbst bewerben“. Das zählt wie „Im Fenster erledigen“ als Absendefreigabe für diese Fassung. Voraussetzungen wie dort: Fassung aktuell, Fenster frei, Not-Aus aus, Portal an.
2. **Öffnen.** Der Worker lädt die Seite wie beim Vorbereiten (mit dem Sprung zum Bewerbungslink) und lehnt Cookies ab.
   - Sperre beim Laden, Anzeige weg oder DNS-Fehler: kein Fenster. Die Karte bleibt bei „Selbst bewerben“; bei Sperre oder Anzeige weg verschwindet der Fenster-Knopf.
   - Findet er das Formular diesmal doch: Er füllt sofort wie im normalen Fenster und übergibt.
   - Sonst öffnet er die Sperre (Anmeldung und CAPTCHA brauchen Anfragen nach außen), schaltet die Absende-Erkennung noch nicht ein und übergibt mit dem Balken „Du bist dran: Hindernis lösen, dann in der Karte auf Jetzt ausfüllen“.
3. **Hindernis.** Felix löst CAPTCHA oder Anmeldung im Fenster. Konten legt nur er an. Was er in dieser Phase klickt, wertet der Bot nicht als Absenden.
4. **Ausfüllen.** Felix klickt in der Karte „Jetzt ausfüllen“. Der Worker sucht das Formular auf der aktuellen Seite (höchstens ein Sprung zum Bewerbungslink), schaltet die Absende-Erkennung für den echten Formular-Host ein, füllt wie sonst (Text, Auswahl, Lebenslauf und Anschreiben; gesperrte Felder nur mit Standardwert; AGB nie), markiert das Formular und übergibt mit „Du bist dran“.
   - Kein Formular gefunden (Felix ist noch nicht dort, Formular im iFrame oder in einem zweiten Tab): Hinweis in der Karte, Felix kann weiterklicken und es noch einmal versuchen.
   - Ausfüllen gescheitert: Hinweis, nochmal versuchen oder selbst ausfüllen.
   - Je Sitzung füllt der Bot höchstens einmal erfolgreich aus.
5. **Absenden.** Felix prüft, setzt das Häkchen und schickt ab. Erkennung und Verbuchung wie im normalen Fenster: „abgeschickt“ wird verbucht; „fehlgeschlagen“ lässt die Seite offen; „unklar“ fragt „Ist raus / Ist nicht raus“.
6. **Rückweg.** Wo das normale Fenster auf „Bereit“ zurückfällt, fällt das Selbst-Fenster auf „Selbst bewerben“ zurück:
   - Sitzung endet, **bevor** der Bot ausgefüllt hat (beendet, 15 Minuten Ruhe, Absturz, Not-Aus): zurück auf „Selbst bewerben“. Der Bot hat in dieser Phase nichts beobachtet; hat Felix doch selbst abgeschickt, meldet er es dort mit „Habe ich selbst abgeschickt“.
   - Sitzung endet **nach** dem Ausfüllen ohne erkanntes Absenden: „unklar“ wie bisher; nach einem gescheiterten Absenden zurück auf „Selbst bewerben“.
   - „Ist nicht raus“, das Fenster kam nicht binnen 10 Minuten, der Worker lehnte ab: zurück auf „Selbst bewerben“.
   - Ein Absturz öffnet und füllt nie von selbst neu.

## 5. Karte (Sales-Oberfläche, Reiter Bewerbungen)

- **Selbst bewerben:** wie bisher PDF, Originalseite, Feldwerte. Dazu, wenn erlaubt: Knopf „Im Fenster selbst bewerben“ mit dem Satz „Der Bot öffnet die Seite im Fenster. Du löst CAPTCHA oder Anmeldung, dann füllt der Bot auf Knopfdruck aus. Abschicken tust du.“ Darunter der Hinweis „Der Bot schickt hier nichts ab. Nur bestätigen, wenn du dich selbst auf der Seite beworben hast.“, der Haken „Ja, ich habe mich selbst beworben“ und der Knopf „Habe ich selbst abgeschickt“.
- **Im Fenster, vor dem Ausfüllen:** „Du bist dran – im Fenster oben: CAPTCHA oder Anmeldung lösen, bis das Bewerbungsformular zu sehen ist.“, ggf. der Hinweis aus Schritt 4, Knöpfe „Jetzt ausfüllen“ und „Sitzung beenden“.
- **Während des Ausfüllens:** „Der Bot füllt aus …“, Knopf „Sitzung beenden“.
- **Nach dem Ausfüllen:** „Du bist dran – im Fenster oben: prüfen, Häkchen setzen, selbst abschicken.“, Knopf „Sitzung beenden“.
- Das Fenster selbst sitzt wie bisher oben im Reiter.

## 6. Nicht im Umfang

Mehrseitige Formulare (zweites Ausfüllen nach „Weiter“), Formulare in iFrames oder zweiten Tabs, ein Fenster bei Sperre beim Laden.
