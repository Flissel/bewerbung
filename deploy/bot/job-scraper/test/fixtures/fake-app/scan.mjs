// Nachbau von career-ops' scan.mjs fuer test/lauf.test.mjs. Verhalten ueber
// FAKE_SCAN: ok | quellenfehler | fatal | leer | nach-verlauf. Schreibt wie
// das Original eine Pipeline-Zeile und genau eine Quittung auf stdout.
// nach-verlauf: wie das Original, wenn es nach den Schreibzugriffen auf
// pipeline.md und scan-history.tsv stirbt - Verlaufszeile da, Exit 1, keine
// Quittung.
import { appendFileSync, existsSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const root = process.env.CAREER_OPS_ROOT;
const modus = process.env.FAKE_SCAN ?? 'ok';
appendFileSync(join(root, 'fake-aufrufe.log'), `scan ${process.argv.slice(2).join(' ')}\n`);

if (existsSync(join(root, 'data', 'pipeline.md.lock'))) {
  console.error('Fatal: pipeline lock timeout');
  process.exit(1);
}
if (modus === 'fatal') {
  console.error('Fatal: portals.yml kaputt');
  process.exit(1);
}

const urls = modus === 'leer' ? [] : ['https://job-boards.greenhouse.io/beispiel/jobs/111'];
mkdirSync(join(root, 'data'), { recursive: true });
for (const url of urls) {
  appendFileSync(join(root, 'data', 'pipeline.md'), `- [ ] ${url} | Beispiel GmbH | KI-Entwickler (m/w/d) | München\n`);
}
if (modus === 'nach-verlauf') {
  appendFileSync(join(root, 'data', 'scan-history.tsv'), `${urls[0]}\t2026-10-10\tgreenhouse\tKI-Entwickler (m/w/d)\tBeispiel GmbH\tadded\n`);
  console.error('Fatal: write receipt: ENOSPC');
  process.exit(1);
}
const errors = modus === 'quellenfehler' ? [{ company: 'RemoteOK', error: 'HTTP 503' }] : [];
console.error('Portal Scan (Zusammenfassung fuer das Protokoll)');
process.stdout.write(`${JSON.stringify({
  version: 'careerops.scan.receipt@1', date: '2026-10-10', scanned: 3, skipped: 0, found: 42,
  filtered: 41 - urls.length, duplicates: 1, added: urls.length, added_urls: urls, errors,
  unverified_zero: [], dry_run: false,
})}\n`);
process.exitCode = errors.length > 0 ? 2 : 0;
