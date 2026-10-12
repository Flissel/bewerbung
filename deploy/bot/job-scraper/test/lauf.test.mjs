// Tests fuer lauf.sh. career-ops wird durch die drei Skripte in
// test/fixtures/fake-app/ ersetzt (APP_DIR), damit die Exit-Code-Regeln
// ohne Netz und ohne Browser pruefbar sind.
//
//   node --test test/lauf.test.mjs
//
// Linux (im Abbild): bash, flock und timeout aus dem System.
// Windows: Git Bash; flock gibt es dort nicht, ein Platzhalter steht ein.
// Den echten flock-Fall prueft der letzte Test nur unter Linux.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HIER = dirname(fileURLToPath(import.meta.url));
const BOT_DIR = join(HIER, '..');
const LAUF = join(BOT_DIR, 'lauf.sh');
const FAKE_APP = join(HIER, 'fixtures', 'fake-app');
const WINDOWS = process.platform === 'win32';
const GIT_BASH = 'C:\\Program Files\\Git\\bin\\bash.exe';
const BASH = WINDOWS ? GIT_BASH : 'bash';
const ohneBash = WINDOWS && !existsSync(GIT_BASH) ? 'Git Bash fehlt' : false;

// Pfade fuer bash immer mit Schraegstrich: Git Bash und Node verstehen
// beide "C:/...", mit Backslashes nur Node.
const posix = (p) => p.replace(/\\/g, '/');

function suchpfad() {
  const vorne = [dirname(process.execPath)];
  if (WINDOWS) {
    const platzhalter = mkdtempSync(join(tmpdir(), 'lauf-bin-'));
    writeFileSync(join(platzhalter, 'flock'), '#!/bin/sh\nexit 0\n');
    vorne.unshift(platzhalter, 'C:\\Program Files\\Git\\usr\\bin');
  }
  return [...vorne, process.env.PATH ?? process.env.Path ?? ''].join(delimiter);
}
const PATH = suchpfad();

function datenordner({ profil = true } = {}) {
  const daten = mkdtempSync(join(tmpdir(), 'lauf-daten-'));
  mkdirSync(join(daten, 'config'));
  writeFileSync(join(daten, 'portals.yml'), 'title_filter:\n  positive: ["KI"]\n');
  if (profil) writeFileSync(join(daten, 'config', 'profile.yml'), 'candidate:\n  location: München\n');
  return daten;
}

function umgebung(daten, extra = {}) {
  const env = {};
  for (const [name, wert] of Object.entries(process.env)) {
    if (!name.startsWith('CAREER_OPS_') && name.toUpperCase() !== 'PATH') env[name] = wert;
  }
  return {
    ...env,
    PATH,
    CAREER_OPS_ROOT: posix(daten),
    APP_DIR: posix(FAKE_APP),
    BOT_DIR: posix(BOT_DIR),
    ...extra,
  };
}

function lauf(daten, extra = {}, args = []) {
  const r = spawnSync(BASH, [posix(LAUF), ...args], { env: umgebung(daten, extra), encoding: 'utf8', timeout: 60_000 });
  if (r.error) throw r.error;
  return r;
}

const dateien = (daten, ordner) => (existsSync(join(daten, ordner)) ? readdirSync(join(daten, ordner)).sort() : []);
const aufrufe = (daten) =>
  existsSync(join(daten, 'fake-aufrufe.log')) ? readFileSync(join(daten, 'fake-aufrufe.log'), 'utf8').trim().split('\n') : [];

test('normaler Lauf: Quittung, Online-Pruefung, Kandidaten, keine Reste', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten);
  assert.equal(r.status, 0, r.stderr);

  const laeufe = dateien(daten, 'laeufe');
  const quittung = laeufe.find((n) => n.endsWith('-scan.json'));
  assert.ok(quittung, `keine Quittung in ${laeufe}`);
  const stempel = quittung.replace('-scan.json', '');
  assert.match(stempel, /^\d{8}T\d{6}Z$/);
  assert.deepEqual(laeufe, [
    `${stempel}-liveness.log`, `${stempel}-liveness.txt`, `${stempel}-scan.json`, `${stempel}-scan.log`, `${stempel}-urls.txt`,
  ]);
  assert.equal(JSON.parse(readFileSync(join(daten, 'laeufe', quittung), 'utf8')).version, 'careerops.scan.receipt@1');

  assert.deepEqual(dateien(daten, 'kandidaten'), [`${stempel}.jsonl`]);
  const zeilen = readFileSync(join(daten, 'kandidaten', `${stempel}.jsonl`), 'utf8').trim().split('\n').map((z) => JSON.parse(z));
  assert.equal(zeilen.length, 1);
  assert.equal(zeilen[0].firma, 'Beispiel GmbH');
  assert.equal(zeilen[0].jd_quelle, 'fetch-jd');
  assert.match(zeilen[0].jd_text, /Lagerroboter/);

  assert.deepEqual(aufrufe(daten), [
    'scan --json --quiet',
    `liveness --no-fallback --throttle --file ${posix(join(daten, 'laeufe', `${stempel}-urls.txt`))}`,
  ]);
  assert.match(r.stderr, /fertig: kandidaten\/\d{8}T\d{6}Z\.jsonl \(1 Zeilen\)/);
});

test('Quellenfehler (Scan-Exit 2) bricht nicht ab', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'quellenfehler' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Scan mit Quellenfehlern \(Exit 2\)/);
  assert.match(r.stderr, /Quellenfehler RemoteOK: HTTP 503/);
  assert.equal(dateien(daten, 'kandidaten').length, 1);
});

test('Scan-Abbruch endet mit 1, ohne Quittung und ohne Kandidaten', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'fatal' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /ABBRUCH: Scan endete mit Exit 1/);
  assert.deepEqual(dateien(daten, 'kandidaten'), []);
  assert.equal(dateien(daten, 'laeufe').filter((n) => n.endsWith('.json') || n.endsWith('.teil')).length, 0);
  assert.match(readFileSync(join(daten, 'laeufe', dateien(daten, 'laeufe')[0]), 'utf8'), /portals\.yml kaputt/);
});

test('Scan stirbt nach dem Verlauf, ohne Quittung: Abbruch nennt die neuen Verlaufszeilen', { skip: ohneBash }, () => {
  const daten = datenordner();
  mkdirSync(join(daten, 'data'));
  const verlauf = join(daten, 'data', 'scan-history.tsv');
  writeFileSync(verlauf, 'url\tfirst_seen\tportal\ttitle\tcompany\tstatus\nhttps://beispiel.invalid/alt\t2026-10-01\tgreenhouse\tAlt\tAlt GmbH\tadded\n');

  const r = lauf(daten, { FAKE_SCAN: 'nach-verlauf' });
  assert.equal(r.status, 1);
  assert.match(
    r.stderr,
    /ABBRUCH: Scan endete mit Exit 1 ohne Quittung, hat aber 1 neue Zeile\(n\) in data\/scan-history\.tsv eingetragen - diese Stellen stehen in data\/pipeline\.md und erscheinen in keiner Kandidatenliste; von Hand pruefen/,
  );
  assert.equal(readFileSync(verlauf, 'utf8').trim().split('\n').length, 3);
  assert.deepEqual(dateien(daten, 'kandidaten'), []);
  assert.equal(dateien(daten, 'laeufe').filter((n) => n.endsWith('.json') || n.endsWith('.teil')).length, 0);

  // ohne neue Verlaufszeile bleibt es bei der schlichten Meldung
  const schlicht = lauf(daten, { FAKE_SCAN: 'fatal' });
  assert.equal(schlicht.status, 1);
  assert.match(schlicht.stderr, /ABBRUCH: Scan endete mit Exit 1 - Protokoll laeufe\//);
  assert.doesNotMatch(schlicht.stderr, /neue Zeile\(n\)/);
});

test('abgebrochene Online-Pruefung: Quittung bleibt, --nachholen scannt nicht erneut', { skip: ohneBash }, () => {
  const daten = datenordner();
  const erst = lauf(daten, { FAKE_LIVENESS: 'fatal' });
  assert.equal(erst.status, 1);
  assert.match(erst.stderr, /Online-Pruefung abgebrochen \(Exit 1\) - nachholen mit: lauf\.sh --nachholen \d{8}T\d{6}Z/);
  assert.deepEqual(dateien(daten, 'kandidaten'), []);
  const stempel = /--nachholen (\d{8}T\d{6}Z)/.exec(erst.stderr)[1];
  assert.ok(existsSync(join(daten, 'laeufe', `${stempel}-scan.json`)));

  const dann = lauf(daten, {}, ['--nachholen', stempel]);
  assert.equal(dann.status, 0, dann.stderr);
  assert.deepEqual(dateien(daten, 'kandidaten'), [`${stempel}.jsonl`]);
  assert.equal(aufrufe(daten).filter((a) => a.startsWith('scan')).length, 1);
});

test('Lauf meldet offene Laeufe (Quittung ohne Kandidatenliste), ohne zu blockieren', { skip: ohneBash }, () => {
  const daten = datenordner();
  const ersterLauf = lauf(daten);
  assert.equal(ersterLauf.status, 0, ersterLauf.stderr);
  assert.doesNotMatch(ersterLauf.stderr, /offen:/);
  const fertig = dateien(daten, 'laeufe').find((n) => n.endsWith('-scan.json')).replace('-scan.json', '');

  // Quittung eines frueheren, abgebrochenen Laufs: Stempel ohne Kandidatenliste
  const offen = '20260101T040000Z';
  copyFileSync(join(daten, 'laeufe', `${fertig}-scan.json`), join(daten, 'laeufe', `${offen}-scan.json`));

  const zweiter = lauf(daten);
  assert.equal(zweiter.status, 0, zweiter.stderr);
  assert.match(zweiter.stderr, new RegExp(`offen: Lauf ${offen} ohne Kandidatenliste - nachholen mit: lauf\\.sh --nachholen ${offen}`));
  assert.equal(zweiter.stderr.match(/offen: Lauf/g).length, 1);
  assert.doesNotMatch(zweiter.stderr, new RegExp(`offen: Lauf ${fertig}`));

  // Beim Nachholen wird der Lauf, der gerade nachgeholt wird, nicht als offen gemeldet
  const nachholen = lauf(daten, {}, ['--nachholen', offen]);
  assert.equal(nachholen.status, 0, nachholen.stderr);
  assert.doesNotMatch(nachholen.stderr, /offen: Lauf/);
  assert.ok(dateien(daten, 'kandidaten').includes(`${offen}.jsonl`));

  const danach = lauf(daten);
  assert.equal(danach.status, 0, danach.stderr);
  assert.doesNotMatch(danach.stderr, /offen: Lauf/);
});

test('Lauf ohne neue Stellen: leere Kandidatendatei, keine Online-Pruefung', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'leer' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /keine neuen Stellen/);
  const [datei] = dateien(daten, 'kandidaten');
  assert.equal(readFileSync(join(daten, 'kandidaten', datei), 'utf8'), '');
  assert.equal(aufrufe(daten).filter((a) => a.startsWith('liveness')).length, 0);
});

test('alte career-ops-Sperre wird vor dem Scan entfernt', { skip: ohneBash }, () => {
  const daten = datenordner();
  mkdirSync(join(daten, 'data', 'pipeline.md.lock'), { recursive: true });
  writeFileSync(join(daten, 'data', 'pipeline.md.lock', 'owner.json'), '{"pid":7}');
  const r = lauf(daten);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /alte career-ops-Sperre entfernt: data\/pipeline\.md\.lock/);
  assert.equal(existsSync(join(daten, 'data', 'pipeline.md.lock')), false);
});

test('fehlende profile.yml: Abbruch vor dem Scan', { skip: ohneBash }, () => {
  const daten = datenordner({ profil: false });
  const r = lauf(daten);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /config\/profile\.yml fehlt - erst daten_hochladen\.ps1 ausfuehren/);
  assert.deepEqual(aufrufe(daten), []);
});

test('Datenwurzel fehlt oder ist aufgespalten: Abbruch vor dem Scan', { skip: ohneBash }, () => {
  const daten = datenordner();
  const ohne = lauf(daten, { CAREER_OPS_ROOT: '' });
  assert.equal(ohne.status, 1);
  assert.match(ohne.stderr, /CAREER_OPS_ROOT ist nicht gesetzt/);

  const geteilt = lauf(daten, { CAREER_OPS_PIPELINE: '/tmp/anderswo.md' });
  assert.equal(geteilt.status, 1);
  assert.match(geteilt.stderr, /CAREER_OPS_PIPELINE ist gesetzt - erlaubt ist nur CAREER_OPS_ROOT/);
  assert.deepEqual(aufrufe(daten), []);
});

test('abgelaufene Stelle (check-liveness Exit 1 mit Schlusszeile): Lauf geht weiter', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_LIVENESS: 'abgelaufen' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Results: 0 active {2}1 expired/);
  assert.match(r.stderr, /uebersprungen \(expired\)/);
  const [datei] = dateien(daten, 'kandidaten');
  assert.equal(readFileSync(join(daten, 'kandidaten', datei), 'utf8'), '');
});

test('falscher Aufruf endet mit 64', { skip: ohneBash }, () => {
  const daten = datenordner();
  assert.equal(lauf(daten, {}, ['--nachholen', '../../etc']).status, 64);
  assert.equal(lauf(daten, {}, ['--unbekannt']).status, 64);
  assert.deepEqual(aufrufe(daten), []);
});

test('zweiter Lauf waehrend der Sperre endet mit 75', { skip: WINDOWS ? 'echtes flock nur unter Linux' : false }, async () => {
  const daten = datenordner();
  const halter = spawn('flock', [join(daten, '.lauf.sperre'), 'sleep', '5']);
  await new Promise((r) => setTimeout(r, 500));
  try {
    const r = lauf(daten);
    assert.equal(r.status, 75);
    assert.match(r.stderr, /ein anderer Lauf haelt/);
    assert.deepEqual(aufrufe(daten), []);
  } finally {
    halter.kill();
  }
});
