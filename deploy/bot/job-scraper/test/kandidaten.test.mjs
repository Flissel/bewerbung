// Tests fuer kandidaten.mjs. Laufen ohne Netz: fetch und fetch-jd sind
// eingespritzt, alle Antworten kommen aus test/fixtures/.
//
//   node --test test/kandidaten.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as k from '../kandidaten.mjs';

const HIER = dirname(fileURLToPath(import.meta.url));
const FIX = join(HIER, 'fixtures');
const KANDIDATEN = join(HIER, '..', 'kandidaten.mjs');
const lies = (name) => readFileSync(join(FIX, name), 'utf8');
const json = (name) => JSON.parse(lies(name));

const AA_URL = 'https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S';
const AN_URL = 'https://www.arbeitnow.com/jobs/companies/beispiel-ag/ai-engineer-munich-424242';
const RO_URL = 'https://remoteOK.com/remote-jobs/remote-llm-engineer-beispiel-1234567';
const GH_URL = 'https://job-boards.greenhouse.io/beispiel/jobs/4000001';
const PE_URL = 'https://beispiel.jobs.personio.de/job/777';
const GH_ABGELAUFEN = 'https://job-boards.greenhouse.io/beispiel/jobs/4000002';
const WWR_UNSICHER = 'https://weworkremotely.com/remote-jobs/beispiel-ai-developer';

// ---- Task 1: Eingaben lesen ------------------------------------------------

test('Quittung: gueltige Quittung wird gelesen', () => {
  const q = k.leseQuittung(lies('quittung.json'));
  assert.equal(q.found, 512);
  assert.equal(q.added_urls.length, 7);
  assert.equal(q.errors[0].company, 'We Work Remotely');
});

test('Quittung: falsche Version, kaputtes JSON und fehlende Felder werfen', () => {
  const gut = json('quittung.json');
  assert.throws(() => k.leseQuittung('{kein json'), /kein JSON/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, version: 'careerops.scan.receipt@2' })), /Quittungsversion/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, added_urls: 'x' })), /added_urls/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, added_urls: [1] })), /added_urls/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, found: undefined })), /found/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, errors: undefined })), /errors/);
  assert.throws(() => k.leseQuittung('[]'), /kein Objekt/);
});

test('Liveness: nur echte Ergebniszeilen, mit und ohne (api)', () => {
  const l = k.leseLiveness(lies('liveness.txt'));
  assert.equal(l.size, 7);
  assert.equal(l.get(AA_URL), 'active');
  assert.equal(l.get(AN_URL), 'active');
  assert.equal(l.get(GH_ABGELAUFEN), 'expired');
  assert.equal(l.get(WWR_UNSICHER), 'uncertain');
  assert.equal(k.leseLiveness(lies('liveness.txt').replace(/\n/g, '\r\n')).get(PE_URL), 'active');
});

test('Pipeline: Felder, Maskierung, beschriftete Spalten, letzte Zeile gewinnt', () => {
  const p = k.lesePipeline(lies('pipeline.md'));
  assert.deepEqual(p.get(AA_URL), {
    firma: 'Muster Personal GmbH',
    titel: 'KI-Entwickler (m/w/d)',
    ort: 'München · Deutschlandweit (Homeoffice)',
  });
  assert.deepEqual(p.get(AN_URL), { firma: 'Beispiel AG', titel: 'AI Engineer [Python]', ort: 'Munich, Remote' });
  // "posted: ..." an vierter Stelle ist kein Ort
  assert.equal(p.get(RO_URL).ort, null);
  // leere Ortsspalte vor dem Gehalt
  assert.equal(p.get(PE_URL).ort, null);
  // die spaetere Zeile derselben URL gilt
  assert.equal(p.get(GH_URL).titel, 'Agent Engineer');
  // erledigte Zeilen ("- [x]") zaehlen nicht
  assert.equal(p.has('https://job-boards.greenhouse.io/beispiel/jobs/3999999'), false);
});

test('Pipeline: URL mit | wird wie in scan.mjs zu %7C', () => {
  const p = k.lesePipeline('- [ ] https://example.org/job?a=1%7Cb | Firma | Titel\n');
  assert.equal(p.get(k.urlSchluessel('https://example.org/job?a=1|b')).firma, 'Firma');
});

test('Stempel: Laufstempel wird zu ISO-Zeit, Unsinn wirft', () => {
  assert.equal(k.stempelZuIso('20261010T040312Z'), '2026-10-10T04:03:12Z');
  assert.throws(() => k.stempelZuIso('2026-10-10'), /JJJJMMTTThhmmssZ/);
  assert.throws(() => k.stempelZuIso('../../etc'), /JJJJMMTTThhmmssZ/);
});

test('CLI urls: gibt die neuen URLs aus, ungueltige Quittung endet mit 1', () => {
  const ok = spawnSync(process.execPath, [KANDIDATEN, 'urls', join(FIX, 'quittung.json')], { encoding: 'utf8' });
  assert.equal(ok.status, 0, ok.stderr);
  assert.deepEqual(ok.stdout.trim().split('\n'), json('quittung.json').added_urls);
  assert.match(ok.stderr, /gefunden 512, neu 7, Quellenfehler 1/);

  const kaputt = spawnSync(process.execPath, [KANDIDATEN, 'urls', join(FIX, 'pipeline.md')], { encoding: 'utf8' });
  assert.equal(kaputt.status, 1);
  assert.equal(kaputt.stdout, '');
  assert.match(kaputt.stderr, /FEHLER Quittung ist kein JSON/);
});

test('CLI urls: ein Probelauf ist im Protokoll als solcher erkennbar', () => {
  const pfad = join(mkdtempSync(join(tmpdir(), 'quittung-')), 'probe.json');
  writeFileSync(pfad, JSON.stringify({ ...json('quittung.json'), dry_run: true }));
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls', pfad], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Quittung \(Probelauf\): gefunden 512/);
});

test('gesperrte Plattformen: LinkedIn, StepStone, Indeed', () => {
  assert.equal(k.istGesperrt('https://www.linkedin.com/jobs/view/123'), true);
  assert.equal(k.istGesperrt('https://de.linkedin.com/jobs/view/123'), true);
  assert.equal(k.istGesperrt('https://www.stepstone.de/stellenangebote--KI-123.html'), true);
  assert.equal(k.istGesperrt('https://de.indeed.com/viewjob?jk=1'), true);
  assert.equal(k.istGesperrt('https://lnkd.in/abc'), true);
  assert.equal(k.istGesperrt(AA_URL), false);
  assert.equal(k.istGesperrt('https://www.notlinkedin.com/x'), false);
  assert.equal(k.istGesperrt('kein url'), false);
});

test('CLI urls: gesperrte Plattformen gehen nicht in die Online-Pruefung', () => {
  const pfad = join(mkdtempSync(join(tmpdir(), 'quittung-')), 'gesperrt.json');
  const gesperrt = 'https://www.linkedin.com/jobs/view/4242424242';
  writeFileSync(pfad, JSON.stringify({ ...json('quittung.json'), added_urls: [AA_URL, gesperrt] }));
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls', pfad], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stdout, `${AA_URL}\n`);
  assert.match(r.stderr, /ausgelassen \(Plattform mit Scraping-Verbot\): https:\/\/www\.linkedin\.com/);
});

// ---- Task 2: Text und Quellen ------------------------------------------------

test('Quelle aus dem Host', () => {
  assert.equal(k.quelleVon(AA_URL), 'arbeitsagentur');
  assert.equal(k.quelleVon(AN_URL), 'arbeitnow');
  assert.equal(k.quelleVon(RO_URL), 'remoteok');
  assert.equal(k.quelleVon('https://job-boards.eu.greenhouse.io/parloa/jobs/1'), 'greenhouse');
  assert.equal(k.quelleVon(PE_URL), 'personio');
  assert.equal(k.quelleVon(WWR_UNSICHER), 'weworkremotely');
  assert.equal(k.quelleVon('https://karriere.example.org/x'), 'karriere.example.org');
  assert.equal(k.quelleVon('kein url'), 'unbekannt');
});

test('Referenznummer, Slug und ID aus der URL', () => {
  assert.equal(k.arbeitsagenturRefnr(AA_URL), '10000-1234567890-S');
  assert.equal(k.arbeitsagenturRefnr('https://www.arbeitsagentur.de/jobsuche/jobdetail/13635-2fec4937_JB5256623-S/'), '13635-2fec4937_JB5256623-S');
  assert.equal(k.arbeitsagenturRefnr('https://www.arbeitsagentur.de/jobsuche/suche?was=KI'), null);
  assert.equal(k.arbeitsagenturRefnr(GH_URL), null);
  assert.equal(k.arbeitnowSlug(AN_URL), 'ai-engineer-munich-424242');
  assert.equal(k.arbeitnowSlug(GH_URL), null);
  assert.equal(k.remoteokId(RO_URL), '1234567');
  assert.equal(k.remoteokId('https://remoteok.com/remote-jobs/'), null);
});

test('HTML wird zu Text: Absaetze, Listen, Zeichen, kein Skript', () => {
  const t = k.htmlZuText(
    '<p>Wir bauen <strong>KI-Agenten</strong> &amp; Automationen.</p><ul><li>Python</li><li>LLM&nbsp;APIs</li></ul><script>alert(1)</script>',
  );
  assert.equal(t, 'Wir bauen KI-Agenten & Automationen.\n\n- Python\n- LLM APIs');
  assert.equal(k.htmlZuText('Gr&ouml;&szlig;e &#8364; &#x2013; &unbekannt;'), 'Größe € – &unbekannt;');
  assert.equal(k.htmlZuText('<div>   </div>'), '');
});

test('Arbeitsagentur: Detail-API mit Schluessel, Text und Merkmale', async () => {
  const aufrufe = [];
  const fetch = async (url, init) => {
    aufrufe.push({ url, init });
    return { ok: true, status: 200, json: async () => json('aa-detail.json') };
  };
  const d = await k.holeArbeitsagentur(AA_URL, { fetch });
  assert.equal(aufrufe.length, 1);
  assert.equal(
    aufrufe[0].url,
    `https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/${Buffer.from('10000-1234567890-S').toString('base64url')}`,
  );
  assert.equal(aufrufe[0].init.headers['X-API-Key'], 'jobboerse-jobsuche');
  assert.equal(d.jd_text, 'Wir suchen eine:n KI-Entwickler:in.\n\nIhre Aufgaben:\n- Agenten bauen\n- Ablaeufe automatisieren');
  assert.equal(d.titel, 'KI-Entwickler (m/w/d)');
  assert.equal(d.ort, 'München');
  assert.deepEqual(d.merkmale, {
    verguetungsangabe: 'KEINE_ANGABEN',
    homeoffice_moeglich: true,
    private_arbeitsvermittlung: false,
    arbeitnehmerueberlassung: true,
    externe_url: 'https://karriere.example.org/stelle/42',
  });
  assert.equal(k.vermittlerAus(d.merkmale), true);
});

test('Arbeitsagentur: fremde Referenznummer und HTTP-Fehler werfen, leerer Text ist null', async () => {
  const mit = (antwort, status = 200) => ({
    fetch: async () => ({ ok: status === 200, status, json: async () => antwort }),
  });
  await assert.rejects(k.holeArbeitsagentur(AA_URL, mit({ ...json('aa-detail.json'), referenznummer: 'X' })), /nicht die Stelle/);
  await assert.rejects(k.holeArbeitsagentur(AA_URL, mit({}, 403)), /HTTP 403/);
  const leer = await k.holeArbeitsagentur(AA_URL, mit({ ...json('aa-detail.json'), stellenangebotsBeschreibung: ' \r\n ' }));
  assert.equal(leer.jd_text, null);
  assert.equal(await k.holeArbeitsagentur(GH_URL, mit({})), null);
});

test('Vermittler: ja, nein, unbekannt', () => {
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: true, arbeitnehmerueberlassung: false }), true);
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: false, arbeitnehmerueberlassung: false }), false);
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: null, arbeitnehmerueberlassung: false }), null);
  assert.equal(k.vermittlerAus(null), null);
});
