// Tests fuer kandidaten.mjs. Laufen ohne Netz: fetch und fetch-jd sind
// eingespritzt, alle Antworten kommen aus test/fixtures/.
//
//   node --test test/kandidaten.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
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

// ---- Task 3: Sammelquellen, fetch-jd, Anreicherung ----------------------------

// Spielt die Quellen aus den Fixtures nach und merkt sich jeden Abruf.
function nachgestellteQuellen({ aaFehler = false, remoteokFehler = false } = {}) {
  const aufrufe = [];
  const fetch = async (url, init = {}) => {
    aufrufe.push({ url, headers: init.headers ?? {} });
    const antwort = (daten) => ({ ok: true, status: 200, json: async () => structuredClone(daten) });
    if (url.startsWith('https://rest.arbeitsagentur.de/')) {
      if (aaFehler) throw new Error('getaddrinfo ENOTFOUND rest.arbeitsagentur.de');
      return antwort(json('aa-detail.json'));
    }
    if (url === 'https://www.arbeitnow.com/api/job-board-api?page=1') return antwort(json('arbeitnow-seite1.json'));
    if (url === 'https://www.arbeitnow.com/api/job-board-api?page=2') return antwort(json('arbeitnow-seite2.json'));
    if (url.startsWith('https://www.arbeitnow.com/api/job-board-api?page=')) return antwort({ data: [], links: { next: null } });
    if (url === 'https://remoteok.com/api') {
      if (remoteokFehler) return { ok: false, status: 503, json: async () => ({}) };
      return antwort(json('remoteok.json'));
    }
    throw new Error(`unerwarteter Abruf ${url}`);
  };
  const jdAufrufe = [];
  const fuehreJdAus = async (url) => {
    jdAufrufe.push(url);
    return url === GH_URL ? 'Agent Engineer\n\nYou will build agents for robots.' : null;
  };
  return { fetch, aufrufe, fuehreJdAus, jdAufrufe, pause: async () => {}, protokoll: () => {} };
}

function eingaben() {
  return {
    quittung: k.leseQuittung(lies('quittung.json')),
    liveness: k.leseLiveness(lies('liveness.txt')),
    pipeline: k.lesePipeline(lies('pipeline.md')),
    gefundenAm: '2026-10-10T04:03:12Z',
  };
}

test('Anreichern: nur aktive Stellen, in Quittungsreihenfolge, jede mit ihrer Quelle', async () => {
  const q = nachgestellteQuellen();
  const liste = await k.anreichern(eingaben(), q);

  assert.deepEqual(liste.map((x) => x.url), [AA_URL, AN_URL, RO_URL, GH_URL, PE_URL]);
  for (const x of liste) {
    assert.deepEqual(Object.keys(x), [
      'url', 'firma', 'titel', 'ort', 'quelle', 'jd_text', 'jd_quelle', 'gefunden_am', 'vermittler', 'arbeitsagentur',
    ]);
    assert.equal(x.gefunden_am, '2026-10-10T04:03:12Z');
  }
  const [aa, an, ro, gh, pe] = liste;

  assert.equal(aa.jd_quelle, 'arbeitsagentur-api');
  assert.equal(aa.firma, 'Muster Personal GmbH');
  assert.equal(aa.vermittler, true);
  assert.equal(aa.arbeitsagentur.arbeitnehmerueberlassung, true);

  assert.equal(an.jd_quelle, 'arbeitnow-api');
  assert.equal(an.jd_text, 'Wir bauen KI-Agenten & Automationen.\n\n- Python\n- LLM APIs');
  assert.equal(an.vermittler, null);

  assert.equal(ro.jd_quelle, 'remoteok-api');
  assert.equal(ro.jd_text, 'Rolle\nRemote LLM role — build agents.');

  assert.equal(gh.jd_quelle, 'fetch-jd');
  assert.equal(gh.titel, 'Agent Engineer');
  assert.equal(gh.ort, 'München');

  // fetch-jd kennt Personio nicht: kein Text, nichts erfunden
  assert.equal(pe.jd_text, null);
  assert.equal(pe.jd_quelle, 'fehlt');

  // fetch-jd nur fuer Stellen ohne eigene Quelle
  assert.deepEqual(q.jdAufrufe, [GH_URL, PE_URL]);
});

test('Anreichern: Arbeitnow hoert auf, sobald alle Slugs gefunden sind', async () => {
  const q = nachgestellteQuellen();
  await k.anreichern(eingaben(), q);
  const seiten = q.aufrufe.filter((a) => a.url.startsWith('https://www.arbeitnow.com/')).map((a) => a.url);
  assert.deepEqual(seiten, [
    'https://www.arbeitnow.com/api/job-board-api?page=1',
    'https://www.arbeitnow.com/api/job-board-api?page=2',
  ]);
});

test('Anreichern: Arbeitnow fragt hoechstens 15 Seiten ab', async () => {
  const aufrufe = [];
  const fetch = async (url) => {
    aufrufe.push(url);
    return { ok: true, status: 200, json: async () => ({ data: [{ slug: 'anderes' }], links: { next: 'weiter' } }) };
  };
  const texte = await k.holeArbeitnowTexte(['gibt-es-nicht'], { fetch, pause: async () => {} });
  assert.equal(aufrufe.length, k.ARBEITNOW_MAX_SEITEN);
  assert.equal(texte.size, 0);
});

test('Anreichern: RemoteOK bekommt einen User-Agent', async () => {
  const q = nachgestellteQuellen();
  await k.anreichern(eingaben(), q);
  const ro = q.aufrufe.find((a) => a.url === 'https://remoteok.com/api');
  assert.match(ro.headers['user-agent'], /bewerbung-bot-job-scraper/);
});

test('Anreichern: faellt eine Quelle aus, laufen die anderen weiter', async () => {
  const meldungen = [];
  const q = { ...nachgestellteQuellen({ aaFehler: true, remoteokFehler: true }), protokoll: (m) => meldungen.push(m) };
  const liste = await k.anreichern(eingaben(), q);
  const nachUrl = new Map(liste.map((x) => [x.url, x]));

  assert.equal(nachUrl.get(AA_URL).jd_quelle, 'fehlt');
  assert.equal(nachUrl.get(AA_URL).jd_text, null);
  assert.equal(nachUrl.get(AA_URL).vermittler, null);
  assert.equal(nachUrl.get(AA_URL).firma, 'Muster Personal GmbH');
  assert.equal(nachUrl.get(RO_URL).jd_quelle, 'fehlt');
  assert.equal(nachUrl.get(AN_URL).jd_quelle, 'arbeitnow-api');
  assert.equal(nachUrl.get(GH_URL).jd_quelle, 'fetch-jd');
  assert.ok(meldungen.some((m) => m.includes('ENOTFOUND')));
  assert.ok(meldungen.some((m) => m.includes('HTTP 503')));
});

test('Anreichern: fehlt die Pipeline-Zeile, fuellt die Arbeitsagentur Titel und Firma', async () => {
  const e = eingaben();
  e.pipeline = new Map();
  const liste = await k.anreichern(e, nachgestellteQuellen());
  const aa = liste.find((x) => x.url === AA_URL);
  assert.equal(aa.titel, 'KI-Entwickler (m/w/d)');
  assert.equal(aa.firma, 'Muster Personal GmbH');
  assert.equal(aa.ort, 'München');
  const gh = liste.find((x) => x.url === GH_URL);
  assert.equal(gh.titel, null);
});

test('CLI anreichern: eine JSON-Zeile je Kandidat, Zusammenfassung ins Protokoll', async () => {
  const q = nachgestellteQuellen();
  let ausgabe = '';
  const meldungen = [];
  const code = await k.hauptprogramm(
    ['anreichern', '--quittung', join(FIX, 'quittung.json'), '--liveness', join(FIX, 'liveness.txt'),
      '--pipeline', join(FIX, 'pipeline.md'), '--stempel', '20261010T040312Z'],
    { ...q, schreibe: (t) => { ausgabe += t; }, protokoll: (m) => meldungen.push(m) },
  );
  assert.equal(code, 0);
  const zeilen = ausgabe.trimEnd().split('\n').map((z) => JSON.parse(z));
  assert.equal(zeilen.length, 5);
  assert.ok(meldungen.some((m) => /^Kandidaten: 5 \(/.test(m)));
  assert.ok(meldungen.some((m) => m.includes('uebersprungen (expired)')));
  assert.ok(meldungen.some((m) => m.includes('uebersprungen (uncertain)')));
});

test('CLI anreichern: fehlende Pipeline und Liveness gelten als leer', async () => {
  let ausgabe = '';
  const code = await k.hauptprogramm(
    ['anreichern', '--quittung', join(FIX, 'quittung.json'), '--liveness', join(FIX, 'gibt-es-nicht.txt'),
      '--pipeline', join(FIX, 'gibt-es-nicht.md'), '--stempel', '20261010T040312Z'],
    { ...nachgestellteQuellen(), schreibe: (t) => { ausgabe += t; } },
  );
  assert.equal(code, 0);
  assert.equal(ausgabe, '');
});

test('Anreichern: gesperrte Plattform bleibt draussen, auch wenn sie als aktiv gemeldet waere', async () => {
  const gesperrt = 'https://www.linkedin.com/jobs/view/4242424242';
  const e = eingaben();
  e.quittung = { ...e.quittung, added_urls: [gesperrt, GH_URL] };
  e.liveness = new Map([[gesperrt, 'active'], [GH_URL, 'active']]);
  const meldungen = [];
  const q = { ...nachgestellteQuellen(), protokoll: (m) => meldungen.push(m) };
  const liste = await k.anreichern(e, q);
  assert.deepEqual(liste.map((x) => x.url), [GH_URL]);
  assert.deepEqual(q.jdAufrufe, [GH_URL]);
  assert.ok(meldungen.includes(`uebersprungen (gesperrte Plattform): ${gesperrt}`));
});

test('urls ohne Pfad: Aufruf und Exit 64', () => {
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls'], { encoding: 'utf8' });
  assert.equal(r.status, 64, r.stderr);
  assert.equal(r.stdout, '');
  assert.match(r.stderr, /Aufruf: kandidaten\.mjs urls <quittung\.json>/);
  assert.match(r.stderr, /kandidaten\.mjs anreichern --quittung F --liveness F --pipeline F --stempel/);
});

test('keine einzelne http(s)-URL und Host mit Schlusspunkt werden nicht ausgegeben', async () => {
  // new URL() streicht den Zeilenumbruch und sieht nur den ersten Host: ohne
  // eigene Pruefung ginge das LinkedIn-Stueck als zweite Zeile nach stdout.
  const mehrzeilig = 'https://ok.example/x\nhttps://www.linkedin.com/jobs/1';
  const schlusspunkt = 'https://www.linkedin.com./jobs/2';
  const urls = [mehrzeilig, schlusspunkt, GH_URL];

  assert.equal(k.istEinzelneUrl(GH_URL), true);
  assert.equal(k.istEinzelneUrl(mehrzeilig), false);
  assert.equal(k.istEinzelneUrl('https://ok.example/x https://www.linkedin.com/jobs/1'), false);
  assert.equal(k.istEinzelneUrl('ftp://ok.example/x'), false);
  assert.equal(k.istEinzelneUrl(null), false);
  assert.equal(k.istGesperrt(schlusspunkt), true);
  assert.equal(k.istGesperrt('https://de.indeed.com./viewjob?jk=1'), true);
  assert.equal(k.istGesperrt('https://www.notlinkedin.com./x'), false);

  const pfad = join(mkdtempSync(join(tmpdir(), 'quittung-')), 'unsauber.json');
  writeFileSync(pfad, JSON.stringify({ ...json('quittung.json'), added_urls: urls }));
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls', pfad], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stdout, `${GH_URL}\n`);
  assert.match(
    r.stderr,
    /ausgelassen \(keine einzelne http\(s\)-URL\): "https:\/\/ok\.example\/x\\nhttps:\/\/www\.linkedin\.com\/jobs\/1"/,
  );
  assert.match(r.stderr, /ausgelassen \(Plattform mit Scraping-Verbot\): https:\/\/www\.linkedin\.com\.\/jobs\/2/);

  // anreichern wendet dieselben Regeln an, bevor irgendein Abruf passiert -
  // selbst wenn die Liveness-Datei die rohen URLs als aktiv fuehrt.
  const e = eingaben();
  e.quittung = { ...e.quittung, added_urls: urls };
  e.liveness = new Map(urls.map((u) => [u, 'active']));
  const meldungen = [];
  const q = { ...nachgestellteQuellen(), protokoll: (m) => meldungen.push(m) };
  const liste = await k.anreichern(e, q);
  assert.deepEqual(liste.map((x) => x.url), [GH_URL]);
  assert.deepEqual(q.aufrufe, []);
  assert.deepEqual(q.jdAufrufe, [GH_URL]);
  // die mehrzeilige URL steht als JSON-Zeichenkette im Protokoll: kein Umbruch,
  // also keine erfundene Protokollzeile
  assert.ok(meldungen.includes(`uebersprungen (keine einzelne http(s)-URL): ${JSON.stringify(mehrzeilig)}`));
  assert.ok(meldungen.every((m) => !m.includes('\n')));
  assert.ok(meldungen.includes(`uebersprungen (gesperrte Plattform): ${schlusspunkt}`));
});

test('fetch-jd: Exit 1 ohne stderr ist kein Treffer, mit stderr oder bei fehlendem Skript ein gemeldeter Fehler', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'fetchjd-'));
  try {
    const treffer = join(dir, 'treffer.mjs');
    const keinTreffer = join(dir, 'kein-treffer.mjs');
    const fehlt = join(dir, 'gibt-es-nicht.mjs');
    writeFileSync(treffer, "process.stdout.write('Titel\\n\\nText zu ' + process.argv[2]);\n");
    writeFileSync(keinTreffer, 'process.exit(1);\n');
    const stderrFehler = join(dir, 'stderr-fehler.mjs');
    writeFileSync(stderrFehler, "console.error('\\n  fetch-jd: unexpected error - boom\\nzweite Zeile');\nprocess.exit(1);\n");

    // Exit 0: der Text von stdout
    assert.equal(await k.fetchJdAusfuehren(treffer)(GH_URL), `Titel\n\nText zu ${GH_URL}`);
    // Exit 1 ist fetch-jd.mjs' eigene Antwort "kein Treffer"
    assert.equal(await k.fetchJdAusfuehren(keinTreffer)(GH_URL), null);
    // Exit-Status mit Text auf stderr ist ein echter Fehler (fetch-jd.mjs meldet
    // "unexpected error" so); die erste nicht leere Zeile ist die Meldung
    await assert.rejects(k.fetchJdAusfuehren(stderrFehler)(GH_URL), (e) => e instanceof Error && e.message === 'fetch-jd: unexpected error - boom');
    // alles andere (hier: Skript fehlt, z. B. falsches APP_DIR) ist ein Fehler, kein stilles "kein Treffer"
    await assert.rejects(k.fetchJdAusfuehren(fehlt)(GH_URL), /gibt-es-nicht\.mjs/);

    // anreichern faengt das ab, meldet es und macht weiter
    const e = eingaben();
    e.quittung = { ...e.quittung, added_urls: [GH_URL] };
    e.liveness = new Map([[GH_URL, 'active']]);
    const meldungen = [];
    const q = { ...nachgestellteQuellen(), fuehreJdAus: k.fetchJdAusfuehren(fehlt), protokoll: (m) => meldungen.push(m) };
    const liste = await k.anreichern(e, q);
    assert.equal(liste.length, 1);
    assert.equal(liste[0].jd_quelle, 'fehlt');
    assert.ok(meldungen.some((m) => m.startsWith(`fetch-jd ${GH_URL}: `) && m.includes('gibt-es-nicht.mjs')));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
