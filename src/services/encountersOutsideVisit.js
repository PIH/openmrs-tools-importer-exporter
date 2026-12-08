// HAI-1328: lists the encounters that ZL Central will import without their visit because they are dated outside it
// (before the visit's start, or after its stop), seen in the HSN dry run. The encounter then doesn't show in the
// visit views. Mostly a visit's dates edited after its encounters were entered: a hospital stay shortened, or a
// clinic visit left open for later days and then closed back to its first day.
//
// Runs on SOURCE exports, after the HAI-1306 source data fixes, so it lists what is still outside its visit after
// them (visitStopForEncounters extends a stop over an encounter later the same day, when it can). One row per
// encounter in LOG_HOME/encounters-outside-visit.csv, the input for fixing them on the target afterwards (widen the
// visit, or a visit of its own for each later day).
import { appendCsvRows } from "../utils/csvLog.js";
import { increment } from "../utils/metrics.js";

export const LOG_FILE = 'encounters-outside-visit.csv';

// emrapi's admission encounter type (emr.admissionEncounterType in the PIH configuration): a visit with one is a
// hospital stay
export const ADMISSION_ENCOUNTER_TYPE_UUID = '260566e1-c909-4d61-a96f-c1019291a09d';

export const HEADER = ['patient', 'encounter', 'encounterType', 'encounterDatetime', 'reason', 'visit', 'visitType',
  'visitLocation', 'visitStart', 'visitStop', 'visitDateChanged', 'visitHasAdmission'];

const DATE_REGEX = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/;

// The date's wall-clock time to the second (yyyyMMddHHmmss), for comparing dates the same server wrote
function toSecond(date) {
  const match = DATE_REGEX.exec(date ?? '');
  return match ? match.slice(1, 7).join('') : undefined;
}

/**
 * The record's encounters dated outside their visit, as CSV rows (see HEADER): before the visit's start ("before
 * start"), or after its stop ("after stop"). Voided encounters and visits are skipped.
 */
export function findEncountersOutsideVisit(record) {
  const visits = new Map((record?.visits ?? []).filter(v => !v.voided).map(v => [v.uuid, v]));
  const encounters = (record?.encounters ?? []).filter(e => !e.voided);
  const rows = [];
  for (const encounter of encounters) {
    const visit = visits.get(encounter.visit?.uuid);
    const at = toSecond(encounter.encounterDatetime);
    if (!visit || !at) {
      continue;
    }
    const start = toSecond(visit.startDatetime);
    const stop = toSecond(visit.stopDatetime);
    let reason;
    if (start && at < start) {
      reason = 'before start';
    } else if (stop && at > stop) {
      reason = 'after stop';
    } else {
      continue;
    }
    const hasAdmission = encounters.some(e => e.visit?.uuid === visit.uuid
      && e.encounterType?.uuid === ADMISSION_ENCOUNTER_TYPE_UUID);
    rows.push([record.patient?.uuid, encounter.uuid, encounter.encounterType?.uuid, encounter.encounterDatetime, reason,
      visit.uuid, visit.visitType?.uuid, visit.location?.uuid, visit.startDatetime, visit.stopDatetime,
      visit.dateChanged, hasAdmission ? 'yes' : 'no']);
  }
  return rows;
}

/** Call once the patient file is written: appends the record's encounters outside their visit to LOG_FILE. */
export function logEncountersOutsideVisit(record) {
  const rows = findEncountersOutsideVisit(record);
  if (rows.length > 0) {
    increment('HAI-1328 encounters outside their visit (imported without it)', rows.length);
  }
  return appendCsvRows(LOG_FILE, HEADER, rows);
}
