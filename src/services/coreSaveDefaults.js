// Values openmrs-core fills in when a patient or encounter is saved, which the export doesn't have. Verification treats
// them as equal and counts them.
//
// - Preferred address: when a patient is saved with no preferred (non-voided) address, core marks the first non-voided
//   address preferred (PatientServiceImpl.setPreferredPatientAddress). So an export with no preferred address comes back
//   from the target with one. The address representation has no uuid, so this applies only when no export address is
//   preferred and exactly one target address is: the target's addresses are then given the export's "not preferred".
// - Patient dateCreated: some exports have a patient record dated before its person record. The importer sends the
//   person's dateCreated with the patient (importerService.js, personDateCreated), and the target's patient comes back
//   with the person's dateCreated. When the export's patient is dated before its person and the target's patient
//   dateCreated is the export's person dateCreated (within the audit-date tolerance), the export's value is put back.
//   A patient less than the tolerance before its person is left to the audit-date tolerance, which counts it.
// - Obs location: when an obs is added to an encounter, core gives an obs without a location the encounter's location,
//   group members included (Encounter.addObs). For an obs (matched by uuid) with no location in the export whose target
//   location is its encounter's location, the target's location is removed.

import { AUDIT_DATE_TOLERANCE_MS } from "../utils/utils.js";

let patientDatesCreated = 0;
let preferredAddresses = 0;
let obsLocations = 0;

export function patientDateCreatedCount() {
  return patientDatesCreated;
}

/** Call on the target record and the file contents before verification compares them. Changes targetRecord. */
export function normalizePatientDateCreatedForVerification(targetRecord, fileRecord) {
  const target = targetRecord?.patient;
  const filePatient = Date.parse(fileRecord?.patient?.dateCreated ?? '');
  const filePerson = Date.parse(fileRecord?.patient?.person?.dateCreated ?? '');
  const targetPatient = Date.parse(target?.dateCreated ?? '');
  if ([filePatient, filePerson, targetPatient].some(Number.isNaN) || !(filePatient < filePerson)) {
    return 0;
  }
  if (Math.abs(targetPatient - filePerson) > AUDIT_DATE_TOLERANCE_MS) {
    return 0;
  }
  // Within the tolerance of the export's own patient date: left to the audit-date tolerance (and counted there)
  if (Math.abs(targetPatient - filePatient) <= AUDIT_DATE_TOLERANCE_MS) {
    return 0;
  }
  target.dateCreated = fileRecord.patient.dateCreated;
  patientDatesCreated++;
  return 1;
}

export function preferredAddressCount() {
  return preferredAddresses;
}

export function obsLocationCount() {
  return obsLocations;
}

const isPreferred = (address) => address?.preferred === true;

/** Call on the target record and the file contents before verification compares them. Changes targetRecord. */
export function normalizePreferredAddressForVerification(targetRecord, fileRecord) {
  const fileAddresses = fileRecord?.patient?.person?.addresses;
  const targetAddresses = targetRecord?.patient?.person?.addresses;
  if (!Array.isArray(fileAddresses) || !Array.isArray(targetAddresses) || fileAddresses.length === 0) {
    return 0;
  }
  if (fileAddresses.some(isPreferred) || targetAddresses.filter(isPreferred).length !== 1) {
    return 0;
  }
  for (const address of targetAddresses) {
    address.preferred = false;
  }
  preferredAddresses++;
  return 1;
}

const hasLocation = (obs) => obs?.location !== undefined && obs?.location !== null;

/** Call on the target record and the file contents before verification compares them. Changes targetRecord. */
export function normalizeObsLocationForVerification(targetRecord, fileRecord) {
  const fileObs = new Map();
  const collect = (list) => {
    for (const obs of list ?? []) {
      if (obs?.uuid) fileObs.set(obs.uuid, obs);
      collect(obs?.groupMembers);
    }
  };
  for (const encounter of fileRecord?.encounters ?? []) {
    collect(encounter?.obs);
  }
  let count = 0;
  const fix = (list, encounterLocationUuid) => {
    for (const obs of list ?? []) {
      const file = fileObs.get(obs?.uuid);
      if (file && !hasLocation(file) && encounterLocationUuid && obs?.location?.uuid === encounterLocationUuid) {
        if ('location' in file) {
          obs.location = file.location;
        } else {
          delete obs.location;
        }
        count++;
      }
      fix(obs?.groupMembers, encounterLocationUuid);
    }
  };
  for (const encounter of targetRecord?.encounters ?? []) {
    fix(encounter?.obs, encounter?.location?.uuid);
  }
  obsLocations += count;
  return count;
}
