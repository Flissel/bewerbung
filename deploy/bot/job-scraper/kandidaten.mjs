#!/usr/bin/env node
// kandidaten.mjs - macht aus einem Scan-Lauf von career-ops die
// Kandidatenliste fuer die Bewerbungszentrale.
//
// Eingaben: die Quittung von `scan.mjs --json`, die Ausgabe von
// `check-liveness.mjs` und data/pipeline.md. Ausgabe: eine JSON-Zeile je
// Stelle, die online bestaetigt ist (`active`), mit Firma, Titel, Ort aus
// der Pipeline und dem Anzeigentext aus der Quelle selbst.
//
// Aufrufe (aus lauf.sh):
//   node kandidaten.mjs urls <quittung.json>
//   node kandidaten.mjs anreichern --quittung F --liveness F --pipeline F --stempel JJJJMMTTThhmmssZ
//
// Grundregel: Text wird nie erfunden. Liefert die Quelle nichts, steht in
// der Zeile `jd_text: null` und `jd_quelle: "fehlt"`.
//
// Bewusst ohne Abhaengigkeiten: nur Node-Bordmittel (>= 18), damit das
// Abbild nichts ausser career-ops selbst installieren muss.

import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { execFile } from 'node:child_process';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export const QUITTUNG_VERSION = 'careerops.scan.receipt@1';
export const USER_AGENT = 'Mozilla/5.0 (compatible; bewerbung-bot-job-scraper/1.0)';
const AA_DETAIL = 'https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/';
// öffentlicher Schlüssel der Arbeitsagentur-API, kein Geheimnis
const AA_SCHLUESSEL = 'jobboerse-jobsuche';
const ARBEITNOW_API = 'https://www.arbeitnow.com/api/job-board-api';
export const ARBEITNOW_MAX_SEITEN = 15;
const REMOTEOK_API = 'https://remoteok.com/api';
const JD_MAX_ZEICHEN = 20_000;
const ZEITLIMIT_MS = 15_000;

// ---- Eingaben lesen ------------------------------------------------------

/**
 * Prueft die Quittung von `scan.mjs --json` (careerops.scan.receipt@1).
 * Wirft bei allem, was nicht genau diese Form hat: Eine halb gelesene
 * Quittung waere eine still leere Kandidatenliste.
 */
export function leseQuittung(text) {
  let q;
  try {
    q = JSON.parse(text);
  } catch (err) {
    throw new Error(`Quittung ist kein JSON: ${err.message}`);
  }
  if (!q || typeof q !== 'object' || Array.isArray(q)) throw new Error('Quittung ist kein Objekt');
  if (q.version !== QUITTUNG_VERSION) {
    throw new Error(`unbekannte Quittungsversion ${JSON.stringify(q.version)}, erwartet ${QUITTUNG_VERSION}`);
  }
  if (!Array.isArray(q.added_urls) || !q.added_urls.every((u) => typeof u === 'string')) {
    throw new Error('added_urls fehlt oder ist keine Liste von Zeichenketten');
  }
  if (!Number.isInteger(q.found) || !Number.isInteger(q.added)) throw new Error('found/added fehlen');
  if (!Array.isArray(q.errors)) throw new Error('errors fehlt');
  return q;
}

// check-liveness.mjs schreibt je URL eine Zeile
//   "<Symbol> <ergebnis auf 10 Zeichen> (api) <url>"  bzw. ohne "(api)".
// Begruendungszeilen beginnen mit Leerzeichen und fallen hier heraus.
const LIVENESS_ZEILE = /^\S+\s+(active|expired|uncertain)\s+(?:\(api\)\s+)?(\S+)\s*$/u;

/** Map url -> 'active' | 'expired' | 'uncertain' aus der Ausgabe von check-liveness.mjs. */
export function leseLiveness(text) {
  const ergebnis = new Map();
  for (const zeile of String(text ?? '').split(/\r?\n/)) {
    const m = LIVENESS_ZEILE.exec(zeile);
    if (m) ergebnis.set(m[2], m[1]);
  }
  return ergebnis;
}

/**
 * Schluessel, unter dem eine URL in pipeline.md steht. scan.mjs schreibt
 * nur das erste Wort der URL und ersetzt `|` durch `%7C`
 * (sanitizePipelineUrl); dieselbe Umformung hier, sonst findet die
 * Quittungs-URL ihre Zeile nicht.
 */
export function urlSchluessel(url) {
  return String(url ?? '').trim().split(/\s+/)[0].replace(/\|/g, '%7C');
}

// scan.mjs maskiert \ [ ] mit einem Backslash (sanitizeMarkdownField).
function entmaskieren(text) {
  return text.replace(/\\([\\[\]])/g, '$1');
}

// Beschriftete Zusatzspalten von scan.mjs (formatPipelineOffer).
const BESCHRIFTET = /^(posted|trust|note): /;

/**
 * Liest die offenen Zeilen von data/pipeline.md:
 *   - [ ] {url} | {firma} | {titel} | {ort} | {gehalt} | posted: ... | note: ...
 * Ort und alles danach sind optional. Erledigte Zeilen (`- [x]`) haben ein
 * anderes Format und werden uebergangen. Steht eine URL mehrfach da, gilt
 * die letzte (die juengste, scan.mjs haengt hinten an).
 * @returns {Map<string, {firma: string|null, titel: string|null, ort: string|null}>}
 */
export function lesePipeline(text) {
  const zeilen = new Map();
  for (const roh of String(text ?? '').split(/\r?\n/)) {
    const m = /^- \[ \] (.+)$/.exec(roh.trim());
    if (!m) continue;
    const zellen = m[1].split('|').map((z) => z.trim());
    const url = entmaskieren(zellen[0]);
    if (!/^https?:\/\//i.test(url)) continue;
    const feld = (i) => {
      const wert = zellen[i];
      if (wert === undefined || wert === '' || BESCHRIFTET.test(wert)) return null;
      return entmaskieren(wert);
    };
    zeilen.set(urlSchluessel(url), { firma: feld(1), titel: feld(2), ort: feld(3) });
  }
  return zeilen;
}

// Plattformen mit Bot-Schutz oder Scraping-Verbot (Spec, Abschnitt 14):
// LinkedIn, StepStone, Indeed. Solche URLs bekommen weder Online-Pruefung
// noch Textabruf, auch wenn eine Quelle sie einmal liefern sollte.
const GESPERRT = /(^|\.)((linkedin|stepstone|indeed)\.[a-z]{2,}(\.[a-z]{2,})?|lnkd\.in)$/i;

export function istGesperrt(url) {
  try {
    return GESPERRT.test(new URL(url).hostname);
  } catch {
    return false;
  }
}

/** Wandelt den Laufstempel 20261010T040312Z in 2026-10-10T04:03:12Z. */
export function stempelZuIso(stempel) {
  const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(String(stempel));
  if (!m) throw new Error(`Stempel hat nicht die Form JJJJMMTTThhmmssZ: ${stempel}`);
  return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z`;
}

// ---- Kommandozeile -------------------------------------------------------

export async function hauptprogramm(args, umgebung = {}) {
  const protokoll = umgebung.protokoll ?? ((text) => process.stderr.write(`kandidaten: ${text}\n`));
  const schreibe = umgebung.schreibe ?? ((text) => process.stdout.write(text));
  const [befehl, ...rest] = args;

  if (befehl === 'urls' && rest[0]) {
    const q = leseQuittung(readFileSync(rest[0], 'utf8'));
    const art = q.dry_run === true ? ' (Probelauf)' : '';
    protokoll(`Quittung${art}: gefunden ${q.found}, neu ${q.added}, Quellenfehler ${q.errors.length}`);
    for (const f of q.errors) protokoll(`Quellenfehler ${f.company}: ${f.error}`);
    const erlaubt = q.added_urls.filter((u) => {
      if (!istGesperrt(u)) return true;
      protokoll(`ausgelassen (Plattform mit Scraping-Verbot): ${u}`);
      return false;
    });
    schreibe(erlaubt.map((u) => `${u}\n`).join(''));
    return 0;
  }

  protokoll('Aufruf: kandidaten.mjs urls <quittung.json>');
  return 64;
}

function istHauptmodul() {
  if (!process.argv[1]) return false;
  try {
    return import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href;
  } catch {
    return false;
  }
}

if (istHauptmodul()) {
  hauptprogramm(process.argv.slice(2)).then(
    (code) => {
      process.exitCode = code;
    },
    (err) => {
      process.stderr.write(`kandidaten: FEHLER ${err.message}\n`);
      process.exitCode = 1;
    },
  );
}
