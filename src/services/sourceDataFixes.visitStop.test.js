// Run with: node --test src/services/sourceDataFixes.visitStop.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

// LOG_HOME must point at a temp dir before csvLog.js reads the config.
const logHome = fs.mkdtempSync(path.join(os.tmpdir(), 'sdf-visitstop-'));
process.env.LOG_HOME = logHome;
const { applySourceDataFixes, logSourceDataFixes, FIXES_KEY } = await import('./sourceDataFixes.js');

// Made-up uuids and dates.
const record = () => ({
  patient: { uuid: 'p-1' },
  visits: [{ uuid: 'v1', startDatetime: '2026-08-03T08:00:00.000-0400', stopDatetime: '2026-08-03T12:00:00.000-0400' }],
  encounters: [
    { uuid: 'e1', visit: { uuid: 'v1' }, encounterDatetime: '2026-08-03T16:00:00.000-0400' },   // same day: extended
    { uuid: 'e2', visit: { uuid: 'v1' }, encounterDatetime: '2026-08-05T09:00:00.000-0400' },   // later day: left
  ],
});

test('encounters left after the visit stop are not logged for review (HAI-1328 lists them)', async () => {
  const r = applySourceDataFixes(record());
  assert.equal(r.visits[0].stopDatetime, '2026-08-03T16:00:00.000-0400');
  assert.deepEqual(r[FIXES_KEY].map(f => [f.rule, f.uuid, f.field]), [['visitStopForEncounters', 'v1', 'stopDatetime']]);
  await logSourceDataFixes(r);
  assert.equal(fs.existsSync(path.join(logHome, 'source-data-review.csv')), false);
  const fixes = fs.readFileSync(path.join(logHome, 'source-data-fixes.csv'), 'utf8').trim().split('\n');
  assert.equal(fixes.length, 2);
  assert.match(fixes[1], /,$/);   // empty review column
});
