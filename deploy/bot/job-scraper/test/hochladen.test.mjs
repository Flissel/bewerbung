// Prueft die Riegel in daten_hochladen.ps1, ohne die VM zu beruehren:
// Jeder Fall muss enden, bevor ssh ueberhaupt aufgerufen wird. Der Rechner
// "gibt-es-nicht.invalid" macht einen versehentlichen ssh-Aufruf sichtbar.
//
//   node --test test/hochladen.test.mjs     (nur unter Windows mit pwsh)

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SKRIPT = join(dirname(fileURLToPath(import.meta.url)), '..', 'daten_hochladen.ps1');
const pwsh = spawnSync('pwsh', ['-NoProfile', '-Command', '$PSVersionTable.PSVersion.Major'], { encoding: 'utf8' });
const ohnePwsh = process.platform !== 'win32' || pwsh.status !== 0 ? 'nur unter Windows mit pwsh' : false;

function hochladen(quelle, ...weitere) {
  return spawnSync(
    'pwsh',
    ['-NoProfile', '-File', SKRIPT, '-Quelle', quelle, '-Rechner', 'gibt-es-nicht.invalid', ...weitere],
    { encoding: 'utf8', timeout: 60_000 },
  );
}

function quelle({ marke = false } = {}) {
  const q = mkdtempSync(join(tmpdir(), 'hochladen-'));
  mkdirSync(join(q, 'data'));
  if (marke) writeFileSync(join(q, 'data', 'SCAN-ZUSTAND-AUF-VM.txt'), 'Archiv\n');
  return q;
}

test('nach der Erstbefuellung: Zustand wird verweigert, bevor ssh laeuft', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle({ marke: true }));
  assert.equal(r.status, 1);
  assert.match(r.stderr, /FEHLER: .*SCAN-ZUSTAND-AUF-VM\.txt liegt vor: Der Scan-Zustand gilt auf der VM/);
  assert.doesNotMatch(r.stderr + r.stdout, /ssh gibt-es-nicht/);
});

test('fehlende Datei: Abbruch, bevor ssh laeuft', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle());
  assert.equal(r.status, 1);
  assert.match(r.stderr, /FEHLER: fehlt: .*portals\.yml/);
  assert.doesNotMatch(r.stderr + r.stdout, /ssh gibt-es-nicht/);
});

test('-NurKonfiguration bleibt nach der Erstbefuellung erlaubt', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle({ marke: true }), '-NurKonfiguration');
  assert.equal(r.status, 1);
  // Der Riegel greift nicht; Schluss ist erst bei den fehlenden Dateien.
  assert.match(r.stderr, /FEHLER: fehlt: .*portals\.yml/);
  assert.match(r.stdout, /uebersprungen \(gibt es hier nicht\): data\/blacklist\.md/);
});
