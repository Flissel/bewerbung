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
    // "www.linkedin.com." (Punkt am Ende) ist derselbe Host, nur absolut geschrieben.
    return GESPERRT.test(new URL(url).hostname.replace(/\.$/, ''));
  } catch {
    return false;
  }
}

/**
 * Genau eine http(s)-URL, ohne Leerraum oder Zeilenumbruch. `new URL` streicht
 * Tabulator und Zeilenumbruch still und liest dann nur den ersten Host; ein
 * Eintrag wie "https://a.example/x\nhttps://www.linkedin.com/jobs/1" bestuende
 * die Sperre, ginge aber als zwei Zeilen nach stdout. Solche Eintraege bleiben
 * draussen. Die URL selbst wird nie veraendert: die Liveness-Zeilen haengen an
 * genau dem Text, den `urls` ausgibt.
 */
export function istEinzelneUrl(url) {
  return typeof url === 'string' && /^https?:\/\/\S+$/i.test(url);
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

// ---- Sammelquellen, fetch-jd und Anreicherung -----------------------------

/**
 * Sucht die Slugs in der Arbeitnow-API, Seite fuer Seite, bis alle gefunden
 * sind, eine Seite leer ist, die API keine naechste Seite meldet oder
 * ARBEITNOW_MAX_SEITEN erreicht ist. Ein Fehler beendet die Suche; was bis
 * dahin gefunden war, bleibt.
 * @returns {Promise<Map<string, string|null>>} slug -> Text
 */
export async function holeArbeitnowTexte(slugs, { fetch: fetchFn, pause }, protokoll = () => {}) {
  const offen = new Set(slugs);
  const texte = new Map();
  for (let seite = 1; seite <= ARBEITNOW_MAX_SEITEN && offen.size > 0; seite++) {
    if (seite > 1) await pause(1000);
    let json;
    try {
      json = await holeJson(fetchFn, `${ARBEITNOW_API}?page=${seite}`, {});
    } catch (err) {
      protokoll(`Arbeitnow Seite ${seite}: ${err.message}`);
      break;
    }
    const daten = Array.isArray(json?.data) ? json.data : [];
    for (const job of daten) {
      if (job && offen.has(job.slug)) {
        texte.set(job.slug, jdText(htmlZuText(job.description)));
        offen.delete(job.slug);
      }
    }
    if (daten.length === 0 || json?.links?.next === null) break;
  }
  for (const slug of offen) protokoll(`Arbeitnow: ${slug} nicht in der API gefunden`);
  return texte;
}

/**
 * Ein Abruf des RemoteOK-Feeds (Liste, Eintrag 0 sind Metadaten), Abgleich
 * ueber `id`. RemoteOK erwartet einen User-Agent; holeJson setzt ihn.
 * @returns {Promise<Map<string, string|null>>} id -> Text
 */
export async function holeRemoteokTexte(ids, { fetch: fetchFn }) {
  const texte = new Map();
  if (ids.length === 0) return texte;
  const liste = await holeJson(fetchFn, REMOTEOK_API, {});
  if (!Array.isArray(liste)) throw new Error('RemoteOK: Antwort ist keine Liste');
  const gesucht = new Set(ids);
  for (const job of liste) {
    const id = job && job.id != null ? String(job.id) : null;
    if (id && gesucht.has(id)) texte.set(id, jdText(htmlZuText(job.description)));
  }
  return texte;
}

/**
 * Ruft career-ops' fetch-jd.mjs als eigenen Prozess auf. Exit 0 = Text auf
 * stdout (resolve), Exit 1 ohne Text auf stderr = kein Treffer (resolve null;
 * so meldet es fetch-jd.mjs selbst). Alles andere ist ein Fehler und wird
 * abgelehnt, damit `anreichern` es meldet statt es als "kein Treffer" zu
 * verschlucken: Exit-Status mit Text auf stderr (fetch-jd.mjs meldet einen
 * unerwarteten Fehler so; die erste nicht leere Zeile ist die Meldung), Skript
 * fehlt (falsches APP_DIR), Zeitueberschreitung nach 30 s, zu viel Ausgabe,
 * Prozess nicht startbar.
 * Das Skript wird eigens geprueft: fehlt es, beendet sich node selbst mit
 * Exit 1 - von einem echten "kein Treffer" nicht zu unterscheiden.
 */
export function fetchJdAusfuehren(skript) {
  return (url) =>
    new Promise((resolve, reject) => {
      if (!existsSync(skript)) {
        reject(new Error(`fetch-jd-Skript nicht gefunden: ${skript}`));
        return;
      }
      execFile(
        process.execPath,
        [skript, url],
        { timeout: 30_000, maxBuffer: 8 * 1024 * 1024, encoding: 'utf8' },
        (fehler, stdout, stderr) => {
          if (!fehler) return resolve(stdout);
          // Nur ein Exit-Status ist die Antwort von fetch-jd.mjs. Beim Start-
          // fehler ist code eine Zeichenkette (ENOENT), bei Zeitlimit und Abbruch
          // null (signal gesetzt), beim Pufferueberlauf eine Zeichenkette.
          if (typeof fehler.code === 'number') {
            // Ein echter Fehlschlag laesst Text auf stderr zurueck; "kein
            // Treffer" ist still.
            const meldung = String(stderr ?? '').split('\n').map((z) => z.trim()).find((z) => z !== '');
            return meldung === undefined ? resolve(null) : reject(new Error(meldung));
          }
          reject(fehler);
        },
      );
    });
}

const warte = (ms) => new Promise((r) => setTimeout(r, ms));
const EIGENE_QUELLEN = new Set(['arbeitsagentur', 'arbeitnow', 'remoteok']);

// Warum eine Quittungs-URL nicht weiterkommt - oder 'active', wenn sie darf.
// Die Pruefung auf Einzel-URL und gesperrte Plattform steht vor der
// Liveness-Datei: selbst eine dort als aktiv gefuehrte URL bleibt draussen.
function statusVon(url, liveness) {
  if (!istEinzelneUrl(url)) return 'keine einzelne http(s)-URL';
  if (istGesperrt(url)) return 'gesperrte Plattform';
  return liveness.get(url) ?? 'ungeprueft';
}

/**
 * Baut die Kandidaten: nur URLs aus der Quittung, die check-liveness als
 * `active` gemeldet hat, in der Reihenfolge der Quittung. Jede Quelle ist
 * einzeln abgesichert - faellt eine aus, bekommen nur ihre Stellen
 * `jd_quelle: "fehlt"`, die anderen laufen weiter.
 */
export async function anreichern({ quittung, liveness, pipeline, gefundenAm }, abh) {
  const { fetch: fetchFn, fuehreJdAus, pause = warte, protokoll = () => {} } = abh;
  const deps = { fetch: fetchFn, pause };

  const kandidaten = [];
  for (const url of quittung.added_urls) {
    const status = statusVon(url, liveness);
    if (status !== 'active') {
      // Eine Nicht-Einzel-URL kann Zeilenumbrueche enthalten: als JSON-Zeichenkette
      // ausgeben, sonst faelscht sie weitere Protokollzeilen.
      protokoll(`uebersprungen (${status}): ${istEinzelneUrl(url) ? url : JSON.stringify(url)}`);
      continue;
    }
    const zeile = pipeline.get(urlSchluessel(url));
    if (!zeile) protokoll(`nicht in pipeline.md: ${url}`);
    kandidaten.push({
      url,
      firma: zeile?.firma ?? null,
      titel: zeile?.titel ?? null,
      ort: zeile?.ort ?? null,
      quelle: quelleVon(url),
      jd_text: null,
      jd_quelle: 'fehlt',
      gefunden_am: gefundenAm,
      vermittler: null,
      arbeitsagentur: null,
    });
  }

  const aa = kandidaten.filter((k) => k.quelle === 'arbeitsagentur');
  for (const [i, k] of aa.entries()) {
    if (i > 0) await pause(500);
    try {
      const d = await holeArbeitsagentur(k.url, deps);
      if (!d) {
        protokoll(`Arbeitsagentur: keine Referenznummer in ${k.url}`);
        continue;
      }
      k.firma ??= d.firma;
      k.titel ??= d.titel;
      k.ort ??= d.ort;
      k.arbeitsagentur = d.merkmale;
      k.vermittler = vermittlerAus(d.merkmale);
      if (d.jd_text) {
        k.jd_text = d.jd_text;
        k.jd_quelle = 'arbeitsagentur-api';
      }
    } catch (err) {
      protokoll(`Arbeitsagentur ${k.url}: ${err.message}`);
    }
  }

  const an = kandidaten.filter((k) => k.quelle === 'arbeitnow');
  if (an.length > 0) {
    const texte = await holeArbeitnowTexte(an.map((k) => arbeitnowSlug(k.url)).filter(Boolean), deps, protokoll);
    for (const k of an) {
      const t = texte.get(arbeitnowSlug(k.url));
      if (t) {
        k.jd_text = t;
        k.jd_quelle = 'arbeitnow-api';
      }
    }
  }

  const ro = kandidaten.filter((k) => k.quelle === 'remoteok');
  if (ro.length > 0) {
    try {
      const texte = await holeRemoteokTexte(ro.map((k) => remoteokId(k.url)).filter(Boolean), deps);
      for (const k of ro) {
        const t = texte.get(remoteokId(k.url));
        if (t) {
          k.jd_text = t;
          k.jd_quelle = 'remoteok-api';
        } else {
          protokoll(`RemoteOK: ${k.url} nicht im Feed`);
        }
      }
    } catch (err) {
      protokoll(`RemoteOK: ${err.message}`);
    }
  }

  const rest = kandidaten.filter((k) => !EIGENE_QUELLEN.has(k.quelle));
  for (const [i, k] of rest.entries()) {
    if (i > 0) await pause(500);
    let roh = null;
    try {
      roh = await fuehreJdAus(k.url);
    } catch (err) {
      protokoll(`fetch-jd ${k.url}: ${err.message}`);
    }
    const t = roh == null ? null : jdText(roh);
    if (t) {
      k.jd_text = t;
      k.jd_quelle = 'fetch-jd';
    }
  }

  return kandidaten;
}

// ---- Kommandozeile -------------------------------------------------------

function argument(args, name) {
  const i = args.indexOf(name);
  if (i === -1 || i + 1 >= args.length) throw new Error(`${name} fehlt`);
  return args[i + 1];
}

// Fehlt pipeline.md oder die Liveness-Datei (Lauf ohne neue Stellen), ist
// das leer, kein Fehler.
function leseOderLeer(pfad, protokoll) {
  if (existsSync(pfad)) return readFileSync(pfad, 'utf8');
  protokoll(`${pfad} fehlt - gilt als leer`);
  return '';
}

export async function hauptprogramm(args, umgebung = {}) {
  const protokoll = umgebung.protokoll ?? ((text) => process.stderr.write(`kandidaten: ${text}\n`));
  const schreibe = umgebung.schreibe ?? ((text) => process.stdout.write(text));
  const [befehl, ...rest] = args;

  // Ohne Pfad faellt `urls` bis zur Aufrufhilfe durch (Exit 64).
  if (befehl === 'urls' && rest[0]) {
    const q = leseQuittung(readFileSync(rest[0], 'utf8'));
    const art = q.dry_run === true ? ' (Probelauf)' : '';
    protokoll(`Quittung${art}: gefunden ${q.found}, neu ${q.added}, Quellenfehler ${q.errors.length}`);
    for (const f of q.errors) protokoll(`Quellenfehler ${f.company}: ${f.error}`);
    const erlaubt = q.added_urls.filter((u) => {
      if (!istEinzelneUrl(u)) {
        protokoll(`ausgelassen (keine einzelne http(s)-URL): ${JSON.stringify(u)}`);
        return false;
      }
      if (!istGesperrt(u)) return true;
      protokoll(`ausgelassen (Plattform mit Scraping-Verbot): ${u}`);
      return false;
    });
    schreibe(erlaubt.map((u) => `${u}\n`).join(''));
    return 0;
  }

  if (befehl === 'anreichern') {
    const quittung = leseQuittung(readFileSync(argument(rest, '--quittung'), 'utf8'));
    const liveness = leseLiveness(leseOderLeer(argument(rest, '--liveness'), protokoll));
    const pipeline = lesePipeline(leseOderLeer(argument(rest, '--pipeline'), protokoll));
    const gefundenAm = stempelZuIso(argument(rest, '--stempel'));
    const appDir = process.env.APP_DIR || '/app';
    const kandidaten = await anreichern(
      { quittung, liveness, pipeline, gefundenAm },
      {
        fetch: umgebung.fetch ?? globalThis.fetch,
        fuehreJdAus: umgebung.fuehreJdAus ?? fetchJdAusfuehren(join(appDir, 'fetch-jd.mjs')),
        pause: umgebung.pause,
        protokoll,
      },
    );
    schreibe(kandidaten.map((k) => `${JSON.stringify(k)}\n`).join(''));
    const jeQuelle = {};
    for (const k of kandidaten) jeQuelle[k.jd_quelle] = (jeQuelle[k.jd_quelle] ?? 0) + 1;
    protokoll(`Kandidaten: ${kandidaten.length} (${Object.entries(jeQuelle).map(([q, n]) => `${q} ${n}`).join(', ') || 'keine'})`);
    return 0;
  }

  protokoll('Aufruf: kandidaten.mjs urls <quittung.json>');
  protokoll('        kandidaten.mjs anreichern --quittung F --liveness F --pipeline F --stempel JJJJMMTTThhmmssZ');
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
