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

// ---- Text und Quellen ----------------------------------------------------

/** Kurzname der Quelle aus dem Host der Anzeige. */
export function quelleVon(url) {
  let host;
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return 'unbekannt';
  }
  if (host === 'www.arbeitsagentur.de') return 'arbeitsagentur';
  if (host === 'www.arbeitnow.com') return 'arbeitnow';
  if (host === 'remoteok.com' || host === 'www.remoteok.com') return 'remoteok';
  if (host === 'greenhouse.io' || host.endsWith('.greenhouse.io')) return 'greenhouse';
  if (/\.jobs\.personio\.(de|com)$/.test(host)) return 'personio';
  if (host === 'weworkremotely.com') return 'weworkremotely';
  if (host === 'jobs.lever.co' || host === 'jobs.eu.lever.co') return 'lever';
  if (host === 'jobs.ashbyhq.com') return 'ashby';
  if (host.endsWith('.myworkdayjobs.com')) return 'workday';
  return host;
}

/**
 * Referenznummer aus https://www.arbeitsagentur.de/jobsuche/jobdetail/<refnr>
 * (letztes Pfadstueck, so baut der career-ops-Provider die URL).
 */
export function arbeitsagenturRefnr(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.hostname !== 'www.arbeitsagentur.de') return null;
  const m = /^\/jobsuche\/jobdetail\/([^/]+)\/?$/.exec(u.pathname);
  if (!m) return null;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return null;
  }
}

/** Slug einer Arbeitnow-Anzeige = letztes Pfadstueck der URL. */
export function arbeitnowSlug(url) {
  try {
    const u = new URL(url);
    if (u.hostname !== 'www.arbeitnow.com') return null;
    return u.pathname.split('/').filter(Boolean).pop() ?? null;
  } catch {
    return null;
  }
}

/** ID einer RemoteOK-Anzeige = Zahl am Ende der URL. */
export function remoteokId(url) {
  try {
    const u = new URL(url);
    if (!/^(www\.)?remoteok\.com$/i.test(u.hostname)) return null;
    const m = /(\d+)\/?$/.exec(u.pathname);
    return m ? m[1] : null;
  } catch {
    return null;
  }
}

const BENANNTE_ZEICHEN = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0',
  auml: 'ä', ouml: 'ö', uuml: 'ü', Auml: 'Ä', Ouml: 'Ö', Uuml: 'Ü',
  szlig: 'ß', euro: '€', ndash: '–', mdash: '—', hellip: '…',
  bdquo: '„', ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’',
  laquo: '«', raquo: '»', bull: '•', middot: '·',
};

// Unbekannte benannte Zeichen bleiben stehen, wie sie sind: lieber ein
// sichtbares "&foo;" als ein geratenes Zeichen.
function zeichenDekodieren(text) {
  return text.replace(/&(#x[0-9a-f]+|#[0-9]+|[a-z][a-z0-9]*);/gi, (ganz, name) => {
    if (name[0] === '#') {
      const hex = name[1] === 'x' || name[1] === 'X';
      const zahl = parseInt(name.slice(hex ? 2 : 1), hex ? 16 : 10);
      return Number.isInteger(zahl) && zahl > 0 && zahl <= 0x10ffff ? String.fromCodePoint(zahl) : ganz;
    }
    return Object.hasOwn(BENANNTE_ZEICHEN, name) ? BENANNTE_ZEICHEN[name] : ganz;
  });
}

/** Leerraum vereinheitlichen, Absaetze erhalten. */
export function textGlaetten(text) {
  return String(text ?? '')
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t\f\v\u00a0]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

/** HTML einer Anzeige in lesbaren Text: Absaetze und Listen bleiben erkennbar. */
export function htmlZuText(html) {
  const ohneTags = String(html ?? '')
    .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<li\b[^>]*>/gi, '\n- ')
    .replace(/<\/(p|div|ul|ol|h[1-6]|tr|table|section|article|blockquote)\s*>/gi, '\n')
    .replace(/<[^>]*>/g, '');
  return textGlaetten(zeichenDekodieren(ohneTags));
}

// Leerer Text ist kein Text: null statt "", damit "fehlt" eindeutig bleibt.
function jdText(text) {
  const t = textGlaetten(text);
  if (!t) return null;
  return t.length > JD_MAX_ZEICHEN ? t.slice(0, JD_MAX_ZEICHEN) : t;
}

async function holeJson(fetchFn, url, kopf) {
  const antwort = await fetchFn(url, {
    headers: { accept: 'application/json', 'user-agent': USER_AGENT, ...kopf },
    redirect: 'error',
    signal: AbortSignal.timeout(ZEITLIMIT_MS),
  });
  if (!antwort.ok) throw new Error(`HTTP ${antwort.status} fuer ${url}`);
  return antwort.json();
}

/**
 * Detailabruf bei der Arbeitsagentur. Liefert den Anzeigentext und die
 * Merkmale, an denen spaetere Stufen die Vermittler-Regel festmachen.
 * Wirft bei Netz-/HTTP-Fehlern und wenn die Antwort zu einer anderen
 * Referenznummer gehoert; null fuer URLs, die keine AA-Anzeige sind.
 */
export async function holeArbeitsagentur(url, { fetch: fetchFn }) {
  const refnr = arbeitsagenturRefnr(url);
  if (!refnr) return null;
  const detail = await holeJson(fetchFn, AA_DETAIL + Buffer.from(refnr).toString('base64url'), {
    'X-API-Key': AA_SCHLUESSEL,
  });
  if (!detail || detail.referenznummer !== refnr) {
    throw new Error(`Arbeitsagentur lieferte nicht die Stelle ${refnr}`);
  }
  const jaNein = (v) => (typeof v === 'boolean' ? v : null);
  const wert = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);
  return {
    jd_text: jdText(detail.stellenangebotsBeschreibung),
    firma: wert(detail.firma),
    titel: wert(detail.stellenangebotsTitel),
    ort: Array.isArray(detail.stellenlokationen) ? wert(detail.stellenlokationen[0]?.adresse?.ort) : null,
    merkmale: {
      verguetungsangabe: wert(detail.verguetungsangabe),
      homeoffice_moeglich: jaNein(detail.homeofficemoeglich),
      private_arbeitsvermittlung: jaNein(detail.istPrivateArbeitsvermittlung),
      arbeitnehmerueberlassung: jaNein(detail.istArbeitnehmerUeberlassung),
      externe_url: wert(detail.externeURL),
    },
  };
}

/**
 * true = Vermittler (private Arbeitsvermittlung oder Arbeitnehmerueberlassung),
 * false = beides ausdruecklich verneint, null = nicht feststellbar.
 */
export function vermittlerAus(merkmale) {
  if (!merkmale) return null;
  const { private_arbeitsvermittlung: pav, arbeitnehmerueberlassung: anue } = merkmale;
  if (pav === true || anue === true) return true;
  if (pav === false && anue === false) return false;
  return null;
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
