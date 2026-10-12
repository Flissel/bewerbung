// Nachbau von career-ops' check-liveness.mjs fuer test/lauf.test.mjs.
// FAKE_LIVENESS: ok | abgelaufen | fatal. Ausgabeformat und Exit-Codes wie
// das Original: 1 schon dann, wenn eine Stelle abgelaufen ist.
import { appendFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const args = process.argv.slice(2);
const modus = process.env.FAKE_LIVENESS ?? 'ok';
appendFileSync(join(process.env.CAREER_OPS_ROOT, 'fake-aufrufe.log'), `liveness ${args.join(' ')}\n`);
if (modus === 'fatal') {
  console.log('Checking 1 URL(s)...\n');
  console.error('Fatal: browserType.launch: Executable does not exist');
  process.exit(1);
}
const urls = readFileSync(args[args.indexOf('--file') + 1], 'utf8').split('\n').map((l) => l.trim()).filter(Boolean);
const ergebnis = modus === 'abgelaufen' ? 'expired' : 'active';
console.log(`Checking ${urls.length} URL(s)... (throttle ~5-10s)\n`);
for (const url of urls) {
  console.log(`${ergebnis === 'active' ? '✅' : '❌'} ${ergebnis.padEnd(10)} (api) ${url}`);
  if (ergebnis !== 'active') console.log('           ATS API 404 - posting removed');
}
const aktiv = ergebnis === 'active' ? urls.length : 0;
console.log(`\nResults: ${aktiv} active  ${urls.length - aktiv} expired  0 uncertain  (${urls.length} via API, no browser)`);
if (aktiv < urls.length) process.exitCode = 1;
