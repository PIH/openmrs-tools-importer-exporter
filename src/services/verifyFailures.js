// LOG_HOME/verify-failures.csv: one row per patient that failed verification, with the fields that differ, as paths
// of field names (never values), so the failures can be grouped and followed up without reading the diffs in the logs
// (which hold patient data). The file is appended to across runs; the time column tells runs apart.
import { appendCsvRows } from "../utils/csvLog.js";

export const LOG_FILE = 'verify-failures.csv';
const HEADER = ['patient', 'verifiedAt', 'differingFields', 'paths'];

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const absent = (v) => v === undefined || v === null;

// Array elements are matched by uuid when every element on both sides has one, otherwise by position.
function arrayPairs(a, b) {
  const all = [...a, ...b];
  if (all.length > 0 && all.every((e) => isObject(e) && typeof e.uuid === 'string')) {
    const byUuid = new Map();
    for (const e of a) byUuid.set(e.uuid, [e, undefined]);
    for (const e of b) byUuid.set(e.uuid, [byUuid.get(e.uuid)?.[0], e]);
    return [...byUuid.values()];
  }
  return Array.from({ length: Math.max(a.length, b.length) }, (_, i) => [a[i], b[i]]);
}

/**
 * The paths of the fields that differ between the export (file) and the target, as "+path" (only on the target),
 * "-path" (only in the export) or "~path" (in both, different). Array levels are written "[]". Values are never
 * included. Sorted, without duplicates.
 */
export function differingPaths(fileRecord, targetRecord) {
  const out = new Set();
  const walk = (f, t, path) => {
    if (absent(f) && absent(t)) return;
    if (absent(t)) { out.add(`-${path}`); return; }
    if (absent(f)) { out.add(`+${path}`); return; }
    if (Array.isArray(f) && Array.isArray(t)) {
      for (const [fe, te] of arrayPairs(f, t)) walk(fe, te, `${path}[]`);
      return;
    }
    if (isObject(f) && isObject(t)) {
      for (const key of new Set([...Object.keys(f), ...Object.keys(t)])) {
        walk(f[key], t[key], path ? `${path}.${key}` : key);
      }
      return;
    }
    if (JSON.stringify(f) !== JSON.stringify(t)) out.add(`~${path}`);
  };
  walk(fileRecord, targetRecord, '');
  return [...out].sort();
}

/** Appends the patient's row to LOG_HOME/verify-failures.csv. Returns a promise that settles once it is written. */
export function recordFailure(patientUuid, fileRecord, targetRecord, now = new Date()) {
  const paths = differingPaths(fileRecord, targetRecord);
  return appendCsvRows(LOG_FILE, HEADER, [[patientUuid, now.toISOString(), paths.length, paths.join(' ')]]);
}
