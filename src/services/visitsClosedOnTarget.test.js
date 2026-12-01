// Run with: node --test src/services/visitsClosedOnTarget.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import { DAEMON_USER_UUID, normalizeForVerification, normalizedCount, sortVisits } from './visitsClosedOnTarget.js';

// Made-up uuids and dates.
const openVisit = (uuid) => ({ uuid, startDatetime: '2026-11-01T08:00:00.000+0000', location: { uuid: 'loc-1' } });
const closed = (visit, by) => ({
  ...visit,
  stopDatetime: '2026-12-01T11:25:05.000+0000',
  dateChanged: '2026-12-01T11:25:05.000+0000',
  changedBy: { uuid: by },
});

test('a visit open in the export and closed on the target by the daemon user is treated as equal', () => {
  const file = { visits: [openVisit('v1')] };
  const target = { visits: [closed(openVisit('v1'), DAEMON_USER_UUID)] };
  assert.equal(normalizeForVerification(target, file), 1);
  assert.deepEqual(target, file);
});

test('the daemon uuid is matched whatever its case', () => {
  const file = { visits: [openVisit('v1')] };
  const target = { visits: [closed(openVisit('v1'), DAEMON_USER_UUID.toLowerCase())] };
  assert.equal(normalizeForVerification(target, file), 1);
  assert.deepEqual(target, file);
});

test('a visit closed by another user still differs', () => {
  const file = { visits: [openVisit('v1')] };
  const target = { visits: [closed(openVisit('v1'), 'some-user')] };
  assert.equal(normalizeForVerification(target, file), 0);
  assert.notDeepEqual(target, file);
});

test('a visit already closed in the export is compared as usual', () => {
  const file = { visits: [closed(openVisit('v1'), 'source-user')] };
  const target = { visits: [closed(openVisit('v1'), DAEMON_USER_UUID)] };
  assert.equal(normalizeForVerification(target, file), 0);
  assert.equal(target.visits[0].changedBy.uuid, DAEMON_USER_UUID);
});

test('other fields of the visit are still compared', () => {
  const file = { visits: [openVisit('v1')] };
  const target = { visits: [{ ...closed(openVisit('v1'), DAEMON_USER_UUID), location: { uuid: 'loc-2' } }] };
  normalizeForVerification(target, file);
  assert.notDeepEqual(target, file);
});

test('visits are matched by uuid, not position, and only the closed one changes', () => {
  const file = { visits: [openVisit('v2'), openVisit('v1')] };
  const target = { visits: [closed(openVisit('v1'), DAEMON_USER_UUID), openVisit('v2')] };
  assert.equal(normalizeForVerification(target, file), 1);
  assert.deepEqual(sortVisits(target), sortVisits(file));
});

test('the count adds up across patients, and records without visits are fine', () => {
  const before = normalizedCount();
  normalizeForVerification({ visits: [closed(openVisit('a'), DAEMON_USER_UUID)] }, { visits: [openVisit('a')] });
  normalizeForVerification({}, {});
  assert.equal(sortVisits({}).visits, undefined);
  assert.equal(normalizedCount(), before + 1);
});
