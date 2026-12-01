// Run with: node --test src/services/verifyFailures.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

// LOG_HOME must point at a temp dir before csvLog.js reads the config.
const logHome = fs.mkdtempSync(path.join(os.tmpdir(), 'vfail-'));
process.env.LOG_HOME = logHome;
const { differingPaths, recordFailure, LOG_FILE } = await import('./verifyFailures.js');

// Made-up records.
test('paths say where the records differ, never the values', () => {
  const file = { patient: { person: { gender: 'F', addresses: [{ cityVillage: 'A', preferred: false }] }, dateCreated: 'x' } };
  const target = { patient: { person: { gender: 'F', addresses: [{ cityVillage: 'A', preferred: true }] }, dateCreated: 'y', extra: 1 } };
  const paths = differingPaths(file, target);
  assert.deepEqual(paths, ['+patient.extra', '~patient.dateCreated', '~patient.person.addresses[].preferred']);
});

test('array elements with uuids are matched by uuid, so order does not matter', () => {
  const file = { visits: [{ uuid: 'v1', stopDatetime: null }, { uuid: 'v2' }] };
  const target = { visits: [{ uuid: 'v2' }, { uuid: 'v1', stopDatetime: 'z' }] };
  assert.deepEqual(differingPaths(file, target), ['+visits[].stopDatetime']);
});

test('an element only on one side shows as the array path', () => {
  assert.deepEqual(differingPaths({ obs: [{ uuid: 'a' }] }, { obs: [{ uuid: 'a' }, { uuid: 'b' }] }), ['+obs[]']);
  assert.deepEqual(differingPaths({ obs: [{ uuid: 'a' }, { uuid: 'b' }] }, { obs: [{ uuid: 'a' }] }), ['-obs[]']);
});

test('equal records have no paths', () => {
  const r = { patient: { uuid: 'p', person: { names: [{ givenName: 'n' }] } } };
  assert.deepEqual(differingPaths(r, structuredClone(r)), []);
});

test('recordFailure appends a row with a header, without values', async () => {
  await recordFailure('p-1', { a: { b: 'secret' } }, { a: { b: 'other' } }, new Date('2026-12-01T00:00:00Z'));
  await recordFailure('p-2', { c: 1 }, {}, new Date('2026-12-01T00:00:01Z'));
  const text = fs.readFileSync(path.join(logHome, LOG_FILE), 'utf8');
  assert.equal(text, 'patient,verifiedAt,differingFields,paths\n'
    + 'p-1,2026-12-01T00:00:00.000Z,1,~a.b\n'
    + 'p-2,2026-12-01T00:00:01.000Z,1,-c\n');
  assert.ok(!text.includes('secret') && !text.includes('other'));
});
