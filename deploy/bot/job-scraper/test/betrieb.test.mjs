// Prueft die Betriebsdateien: Dockerfile, Compose-Datei, systemd-Einheiten.
// Laeuft auf dem Windows-Rechner vor dem Kopieren auf die VM (nicht im
// Abbild - .dockerignore laesst diese Datei draussen).
//
//   node --test test/betrieb.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HIER = dirname(fileURLToPath(import.meta.url));
const SCRAPER = join(HIER, '..');
const BOT = join(SCRAPER, '..');
const lies = (...teile) => readFileSync(join(...teile), 'utf8');
const ohneCR = (pfad) => assert.equal(readFileSync(pfad).includes(0x0d), false, `${pfad} hat CRLF-Zeilenenden`);

// ---- Task 5: Abbild und Compose -----------------------------------------------

test('Dockerfile: Basisabbild und career-ops-Tag passen zur Paketsperre', () => {
  const dockerfile = lies(SCRAPER, 'Dockerfile');
  const sperre = JSON.parse(lies(SCRAPER, 'package-lock.json'));
  const playwright = sperre.packages['node_modules/playwright'].version;

  assert.match(dockerfile, new RegExp(`^FROM mcr\\.microsoft\\.com/playwright:v${playwright.replace(/\./g, '\\.')}-jammy$`, 'm'));
  assert.match(dockerfile, new RegExp(`^ARG CAREER_OPS_TAG=career-ops-v${sperre.version.replace(/\./g, '\\.')}$`, 'm'));
  assert.match(dockerfile, /^ARG CAREER_OPS_COMMIT=[0-9a-f]{40}$/m);
  assert.equal(sperre.packages[''].version, sperre.version);
});

test('Dockerfile: kein Nachladen des Browsers, kein root, Laufskript als Einstieg', () => {
  const dockerfile = lies(SCRAPER, 'Dockerfile');
  // Kommentare duerfen texlive & Co. erwaehnen, Befehle nicht.
  const befehle = dockerfile.split('\n').filter((z) => !z.trimStart().startsWith('#')).join('\n');
  assert.match(befehle, /npm ci --omit=dev --ignore-scripts/);
  assert.match(befehle, /^USER 1000:1000$/m);
  assert.match(befehle, /^ENTRYPOINT \["\/bot\/lauf\.sh"\]$/m);
  assert.doesNotMatch(befehle, /texlive|golang|go\.dev/);
  assert.doesNotMatch(befehle, /^COPY .*career-ops/m);
  ohneCR(join(SCRAPER, 'Dockerfile'));
  ohneCR(join(SCRAPER, 'lauf.sh'));
});

test('.dockerignore haelt Betriebsdateien aus dem Abbild', () => {
  const ignoriert = lies(SCRAPER, '.dockerignore').split('\n').map((z) => z.trim());
  for (const name of ['README.md', 'daten_hochladen.ps1', 'bewerbung-scraper.service', 'bewerbung-scraper.timer', 'test/betrieb.test.mjs', 'test/hochladen.test.mjs']) {
    assert.ok(ignoriert.includes(name), `${name} fehlt in .dockerignore`);
  }
});

const docker = spawnSync('docker', ['compose', 'version'], { encoding: 'utf8' });
const ohneDocker = docker.status === 0 ? false : 'docker compose fehlt auf diesem Rechner';

// Die Definition aus Meilenstein 2, so wie `docker compose config` sie
// ausgibt - ohne leere Felder (null), Build-Kontext relativ zur Compose-Datei.
const JOB_SCRAPER_M2 = {
  profiles: ['job'],
  build: { context: 'job-scraper', dockerfile: 'Dockerfile' },
  container_name: 'bot-job-scraper',
  environment: {
    CAREER_OPS_ROOT: '/daten',
    PLAYWRIGHT_BROWSERS_PATH: '/ms-playwright',
    TZ: 'Europe/Berlin',
  },
  image: 'bewerbung-bot/job-scraper:lokal',
  init: true,
  networks: { 'bewerbung-scraper': null },
  shm_size: 1024 ** 3,
  volumes: [
    { type: 'bind', source: '/home/debian/bewerbung-bot/scraper-daten', target: '/daten', bind: { create_host_path: false } },
  ],
};

function ohneLeereFelder(dienst) {
  const d = Object.fromEntries(Object.entries(dienst).filter(([, wert]) => wert !== null && wert !== undefined));
  d.build = { ...d.build, context: relative(BOT, d.build.context) };
  d.shm_size = Number(d.shm_size);
  return d;
}

test('Compose: Einmal-Dienst mit genau einer Datenwurzel, ohne Port', { skip: ohneDocker }, () => {
  // Ohne --env-file und ohne .env, genau wie der Timer: Compose setzt die
  // ganze Datei ein, bevor Profile wirken - kein Dienst darf hier scheitern.
  const r = spawnSync('docker', ['compose', '-f', join(BOT, 'docker-compose.yml'), '--profile', 'job', 'config', '--format', 'json'], {
    encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stderr);
  const c = JSON.parse(r.stdout);
  assert.equal(c.name, 'bewerbung-bot');
  // Spaetere Meilensteine fuegen Dienste hinzu; der Job-Scraper bleibt, wie er ist.
  assert.ok('job-scraper' in c.services);
  assert.deepEqual(ohneLeereFelder(c.services['job-scraper']), JOB_SCRAPER_M2);
  assert.equal(c.networks['bewerbung-scraper'].name, 'bot-scraper-netz');

  // Keine gemeinsamen Netze, keine gemeinsamen Volumes mit anderen Diensten.
  for (const [name, dienst] of Object.entries(c.services)) {
    if (name === 'job-scraper') continue;
    assert.equal(Object.keys(dienst.networks ?? {}).includes('bewerbung-scraper'), false, `${name} haengt am Scraper-Netz`);
    for (const v of dienst.volumes ?? []) {
      assert.notEqual(v.source, '/home/debian/bewerbung-bot/scraper-daten', `${name} bindet scraper-daten ein`);
    }
  }
});

test('Compose: Warnung steht drin, kein Befehl raeumt fremde Container ab', () => {
  const text = lies(BOT, 'docker-compose.yml');
  assert.match(text, /NIEMALS --remove-orphans/);
  const befehle = text.split('\n').filter((z) => !z.trimStart().startsWith('#')).join('\n');
  assert.doesNotMatch(befehle, /remove-orphans|prune/);
});

// ---- Task 6: systemd-Einheiten -----------------------------------------------

// "Schluessel=Wert" je Abschnitt; Kommentare und Leerzeilen fallen weg.
function einheit(name) {
  const abschnitte = {};
  let aktuell = null;
  for (const zeile of lies(SCRAPER, name).split('\n')) {
    const z = zeile.trim();
    if (!z || z.startsWith('#')) continue;
    const kopf = /^\[(.+)\]$/.exec(z);
    if (kopf) {
      aktuell = abschnitte[kopf[1]] = {};
      continue;
    }
    const i = z.indexOf('=');
    (aktuell[z.slice(0, i)] ??= []).push(z.slice(i + 1));
  }
  return abschnitte;
}

test('Service: Einmal-Lauf als debian, genau der vereinbarte Compose-Aufruf', () => {
  const s = einheit('bewerbung-scraper.service');
  assert.deepEqual(s.Unit.Requires, ['docker.service']);
  assert.match(s.Unit.After[0], /(^| )docker\.service( |$)/);
  assert.deepEqual(s.Service.Type, ['oneshot']);
  assert.deepEqual(s.Service.User, ['debian']);
  assert.deepEqual(s.Service.ExecStart, [
    '/usr/bin/docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/repo/deploy/bot/docker-compose.yml --profile job run --rm job-scraper',
  ]);
  // Aufraeumen nur eines gestoppten Rests, nie mit -f
  assert.deepEqual(s.Service.ExecStartPre, ['-/usr/bin/docker rm bot-job-scraper']);
  // der Docker-Daemon ist festgelegt, nicht aus ~/.docker/config.json gewaehlt
  assert.deepEqual(s.Service.Environment, ['DOCKER_HOST=unix:///run/docker.sock']);
  assert.deepEqual(s.Service.TimeoutStartSec, ['3h']);
  assert.equal(s.Install, undefined);
  ohneCR(join(SCRAPER, 'bewerbung-scraper.service'));
});

test('Timer: taeglich 06:00 Berliner Zeit, holt Verpasstes nach, gestreut', () => {
  const t = einheit('bewerbung-scraper.timer');
  assert.deepEqual(t.Timer.OnCalendar, ['*-*-* 06:00:00 Europe/Berlin']);
  assert.deepEqual(t.Timer.Persistent, ['true']);
  assert.deepEqual(t.Timer.RandomizedDelaySec, ['10min']);
  assert.deepEqual(t.Install.WantedBy, ['timers.target']);
  ohneCR(join(SCRAPER, 'bewerbung-scraper.timer'));
});
