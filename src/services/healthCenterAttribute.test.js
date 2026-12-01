// Run with: node --test src/services/healthCenterAttribute.test.js (built-ins only)
import test from 'node:test';
import assert from 'node:assert/strict';
import { removeImportAddedHealthCenter } from './healthCenterAttribute.js';

// Made-up uuids.
const HC = 'hc-type-0000';
const OTHER = 'phone-type-0000';
const attr = (type, value) => ({ uuid: `${type}-${value}`, value, attributeType: { uuid: type } });
const record = (...attributes) => ({ patient: { person: { attributes } } });

test('removes the Health Center attribute the importer added when the export file has none', () => {
  const target = record(attr(OTHER, '1'), attr(HC, 'facility'));
  removeImportAddedHealthCenter(target, record(attr(OTHER, '1')), HC);
  assert.deepEqual(target, record(attr(OTHER, '1')));
});

test('keeps the Health Center attribute when the export file already has one', () => {
  const target = record(attr(OTHER, '1'), attr(HC, 'facility'));
  const file = record(attr(OTHER, '1'), attr(HC, 'facility'));
  removeImportAddedHealthCenter(target, file, HC);
  assert.deepEqual(target, file);
});

test('removes it when the export file has no attributes at all', () => {
  const target = record(attr(HC, 'facility'));
  removeImportAddedHealthCenter(target, { patient: { person: {} } }, HC);
  assert.deepEqual(target, record());
});

test('changes nothing when the attribute type is not configured or the target has no attributes', () => {
  const target = record(attr(HC, 'facility'));
  removeImportAddedHealthCenter(target, record(), undefined);
  assert.deepEqual(target, record(attr(HC, 'facility')));
  const noAttributes = { patient: { person: {} } };
  removeImportAddedHealthCenter(noAttributes, record(), HC);
  assert.deepEqual(noAttributes, { patient: { person: {} } });
});
