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
