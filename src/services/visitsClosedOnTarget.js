// Visits that were open at export time can be closed on the target after the import, before verification runs. On a
// PIH target, pihcore's PihCloseStaleVisitsTask runs every hour and closes open visits whose last encounter is more than
// 12 hours old (longer for ED visits), as the daemon user. That sets the visit's stopDatetime, dateChanged and changedBy
// on the target, so verification would report every such patient although the import was correct. After the real
// cutover the target closes these visits the same way.
//
// Verification: for a visit that is open in the export file and closed on the target by the daemon user, the file's
// stopDatetime, dateChanged and changedBy are put on the target's visit, and the visit is counted. Anything else about
// the visit is compared as usual. A visit closed by any other user still fails verification.

// Core's daemon user (the same uuid in every OpenMRS install).
export const DAEMON_USER_UUID = 'A4F30A1B-5EB9-11DF-A648-37A07F9C90FB';
const FIELDS = ['stopDatetime', 'dateChanged', 'changedBy'];

let normalized = 0;

export function normalizedCount() {
  return normalized;
}

const isOpen = (visit) => visit?.stopDatetime === undefined || visit?.stopDatetime === null;
const closedByDaemon = (visit) =>
  !isOpen(visit) && String(visit?.changedBy?.uuid ?? '').toUpperCase() === DAEMON_USER_UUID;

/**
 * Call on the target record and the file contents before verification compares them. Changes targetRecord in place.
 * @return the number of visits normalized for this patient
 */
export function normalizeForVerification(targetRecord, fileRecord) {
  const fileVisits = new Map((fileRecord?.visits ?? []).map((v) => [v?.uuid, v]));
  let count = 0;
  for (const target of targetRecord?.visits ?? []) {
    const file = fileVisits.get(target?.uuid);
    if (!file || !isOpen(file) || !closedByDaemon(target)) {
      continue;
    }
    for (const field of FIELDS) {
      if (field in file) {
        target[field] = file[field];
      } else {
        delete target[field];
      }
    }
    count++;
  }
  normalized += count;
  return count;
}

/**
 * Sorts a record's visits by uuid. The order of a patient's visits can change on the target when one is closed, and
 * the order isn't meaningful, so both sides are sorted before they are compared.
 */
export function sortVisits(record) {
  if (Array.isArray(record?.visits)) {
    record.visits.sort((a, b) => String(a?.uuid ?? '').localeCompare(String(b?.uuid ?? '')));
  }
  return record;
}
