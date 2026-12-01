// Run with: node --test src/services/coreSaveDefaults.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizePreferredAddressForVerification,
  normalizeObsLocationForVerification,
  preferredAddressCount,
  obsLocationCount,
} from './coreSaveDefaults.js';

// Made-up values.
const withAddresses = (...addresses) => ({ patient: { person: { addresses } } });
const address = (cityVillage, preferred) => ({ cityVillage, preferred });

test('an address core made preferred is treated as equal when the export has none preferred', () => {
  const file = withAddresses(address('A', false));
  const target = withAddresses(address('A', true));
  assert.equal(normalizePreferredAddressForVerification(target, file), 1);
  assert.deepEqual(target, file);
});

test('addresses are left alone when the export has a preferred one', () => {
  const file = withAddresses(address('A', true), address('B', false));
  const target = withAddresses(address('A', false), address('B', true));
  assert.equal(normalizePreferredAddressForVerification(target, file), 0);
  assert.notDeepEqual(target, file);
});

test('addresses are left alone when the target has more than one preferred, or none', () => {
  const file = withAddresses(address('A', false), address('B', false));
  const two = withAddresses(address('A', true), address('B', true));
  const none = withAddresses(address('A', false), address('B', false));
  assert.equal(normalizePreferredAddressForVerification(two, file), 0);
  assert.equal(normalizePreferredAddressForVerification(none, file), 0);
});

test('other address fields are still compared', () => {
  const file = withAddresses(address('A', false));
  const target = withAddresses(address('B', true));
  normalizePreferredAddressForVerification(target, file);
  assert.notDeepEqual(target, file);
});

const obs = (uuid, location, groupMembers) => ({ uuid, ...(location ? { location: { uuid: location } } : {}), ...(groupMembers ? { groupMembers } : {}) });
const encounter = (location, ...list) => ({ uuid: 'e1', location: { uuid: location }, obs: list });

test('an obs and its group members given the encounter location by core are treated as equal', () => {
  const file = { encounters: [encounter('loc-1', obs('g', null, [obs('m1'), obs('m2')]))] };
  const target = { encounters: [encounter('loc-1', obs('g', 'loc-1', [obs('m1', 'loc-1'), obs('m2', 'loc-1')]))] };
  assert.equal(normalizeObsLocationForVerification(target, file), 3);
  assert.deepEqual(target, file);
});

test('an obs location other than the encounter location still differs', () => {
  const file = { encounters: [encounter('loc-1', obs('o'))] };
  const target = { encounters: [encounter('loc-1', obs('o', 'loc-2'))] };
  assert.equal(normalizeObsLocationForVerification(target, file), 0);
  assert.notDeepEqual(target, file);
});

test('an obs that has a location in the export is compared as usual', () => {
  const file = { encounters: [encounter('loc-1', obs('o', 'loc-3'))] };
  const target = { encounters: [encounter('loc-1', obs('o', 'loc-1'))] };
  assert.equal(normalizeObsLocationForVerification(target, file), 0);
  assert.notDeepEqual(target, file);
});

test('counts add up, and records without addresses or encounters are fine', () => {
  const a = preferredAddressCount();
  const o = obsLocationCount();
  normalizePreferredAddressForVerification({}, {});
  normalizeObsLocationForVerification({}, {});
  normalizePreferredAddressForVerification(withAddresses(address('A', true)), withAddresses(address('A', false)));
  normalizeObsLocationForVerification({ encounters: [encounter('l', obs('x', 'l'))] }, { encounters: [encounter('l', obs('x'))] });
  assert.equal(preferredAddressCount(), a + 1);
  assert.equal(obsLocationCount(), o + 1);
});
