// Run with: node --test src/services/encountersOutsideVisit.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

// LOG_HOME must point at a temp dir before csvLog.js reads the config.
const logHome = fs.mkdtempSync(path.join(os.tmpdir(), 'eov-'));
process.env.LOG_HOME = logHome;
const { findEncountersOutsideVisit, logEncountersOutsideVisit, LOG_FILE, HEADER, ADMISSION_ENCOUNTER_TYPE_UUID } =
  await import('./encountersOutsideVisit.js');

// Made-up uuids and dates.
const visit = (uuid, start, stop, extra = {}) => ({
  uuid, startDatetime: start, stopDatetime: stop, visitType: { uuid: 'vt-1' }, location: { uuid: 'loc-1' },
  dateChanged: '2026-09-01T10:00:00.000-0400', ...extra,
});
const encounter = (uuid, visitUuid, at, type = 'et-consult', extra = {}) => ({
  uuid, visit: { uuid: visitUuid }, encounterDatetime: at, encounterType: { uuid: type }, ...extra,
});
const record = (visits, encounters) => ({ patient: { uuid: 'p-1' }, visits, encounters });
const reasons = rows => rows.map(r => [r[1], r[4]]);

test('encounters inside their visit, at its start or at its stop, are not listed', () => {
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', '2026-08-03T12:00:00.000-0400')], [
    encounter('e1', 'v1', '2026-08-03T08:00:00.000-0400'),
    encounter('e2', 'v1', '2026-08-03T09:00:00.000-0400'),
    encounter('e3', 'v1', '2026-08-03T12:00:00.000-0400'),
  ]);
  assert.deepEqual(findEncountersOutsideVisit(r), []);
});

test('an encounter later on the stop day is listed (left after the stop when the fix could not extend it)', () => {
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', '2026-08-03T12:00:00.000-0400')], [
    encounter('e1', 'v1', '2026-08-03T12:00:01.000-0400'),
  ]);
  assert.deepEqual(reasons(findEncountersOutsideVisit(r)), [['e1', 'after stop']]);
});

test('an encounter on a later day than the stop is listed as after stop, with the visit details', () => {
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', '2026-08-03T12:00:00.000-0400')], [
    encounter('e1', 'v1', '2026-08-03T09:00:00.000-0400'),
    encounter('e2', 'v1', '2026-08-05T09:00:00.000-0400'),
  ]);
  const rows = findEncountersOutsideVisit(r);
  assert.deepEqual(reasons(rows), [['e2', 'after stop']]);
  assert.equal(rows[0].length, HEADER.length);
  assert.deepEqual(Object.fromEntries(HEADER.map((h, i) => [h, rows[0][i]])), {
    patient: 'p-1', encounter: 'e2', encounterType: 'et-consult', encounterDatetime: '2026-08-05T09:00:00.000-0400',
    reason: 'after stop', visit: 'v1', visitType: 'vt-1', visitLocation: 'loc-1',
    visitStart: '2026-08-03T08:00:00.000-0400', visitStop: '2026-08-03T12:00:00.000-0400',
    visitDateChanged: '2026-09-01T10:00:00.000-0400', visitHasAdmission: 'no',
  });
});

test('an encounter before the visit start is listed as before start, also in an open visit', () => {
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', null)], [
    encounter('e1', 'v1', '2026-08-03T07:59:59.000-0400'),
    encounter('e2', 'v1', '2026-08-20T09:00:00.000-0400'),   // open visit: nothing is after its stop
  ]);
  assert.deepEqual(reasons(findEncountersOutsideVisit(r)), [['e1', 'before start']]);
});

test('dates the export wrote without a zone (midnight) are compared too', () => {
  const r = record([visit('v1', '2026-08-03T00:00:00', '2026-08-03T23:59:59')], [
    encounter('e1', 'v1', '2026-08-04T00:00:00'),
  ]);
  assert.deepEqual(reasons(findEncountersOutsideVisit(r)), [['e1', 'after stop']]);
});

test('a visit with an admission encounter is marked, even when the admission itself is inside it', () => {
  const r = record([visit('v1', '2026-06-01T08:00:00.000-0400', '2026-06-02T08:00:00.000-0400')], [
    encounter('adm', 'v1', '2026-06-01T09:00:00.000-0400', ADMISSION_ENCOUNTER_TYPE_UUID),
    encounter('e1', 'v1', '2026-06-09T09:00:00.000-0400'),
  ]);
  const rows = findEncountersOutsideVisit(r);
  assert.deepEqual(reasons(rows), [['e1', 'after stop']]);
  assert.equal(rows[0][HEADER.indexOf('visitHasAdmission')], 'yes');
});

test('encounters without a visit, with a visit not in the record, or voided are skipped', () => {
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', '2026-08-03T12:00:00.000-0400')], [
    { uuid: 'e1', encounterDatetime: '2026-08-09T09:00:00.000-0400', encounterType: { uuid: 'x' } },
    encounter('e2', 'v-gone', '2026-08-09T09:00:00.000-0400'),
    encounter('e3', 'v1', '2026-08-09T09:00:00.000-0400', 'et-consult', { voided: true }),
  ]);
  assert.deepEqual(findEncountersOutsideVisit(r), []);
  assert.deepEqual(findEncountersOutsideVisit({}), []);
});

test('the rows go to the CSV with one header, and a record with none writes nothing', async () => {
  const file = path.join(logHome, LOG_FILE);
  await logEncountersOutsideVisit(record([], []));
  assert.equal(fs.existsSync(file), false);
  const r = record([visit('v1', '2026-08-03T08:00:00.000-0400', '2026-08-03T12:00:00.000-0400')], [
    encounter('e1', 'v1', '2026-08-05T09:00:00.000-0400'),
    encounter('e2', 'v1', '2026-08-06T09:00:00.000-0400'),
  ]);
  await logEncountersOutsideVisit(r);
  await logEncountersOutsideVisit(r);
  const lines = fs.readFileSync(file, 'utf8').trim().split('\n');
  assert.equal(lines[0], HEADER.join(','));
  assert.equal(lines.length, 5);
  assert.equal(lines.filter(l => l.startsWith('patient,')).length, 1);
});
