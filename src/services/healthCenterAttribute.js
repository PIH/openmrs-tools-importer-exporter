// The importer adds a Health Center person attribute to a patient that has none in its export file
// (importerService.js, UHM-9293). Verification must ignore that added attribute, but only then: when the
// export file already has one, the import keeps it, and it is compared like any other attribute.

const hasHealthCenter = (attributes, attributeTypeUuid) =>
  Array.isArray(attributes) && attributes.some((attr) => attr?.attributeType?.uuid === attributeTypeUuid);

/**
 * Removes the Health Center attribute from the target's patient record when the export file has none.
 * Changes targetRecord in place and returns it.
 *
 * @param {object} targetRecord the patient record read back from the target
 * @param {object} fileRecord the patient record from the export file
 * @param {string} attributeTypeUuid the Health Center person attribute type uuid (unset: nothing is removed)
 */
export function removeImportAddedHealthCenter(targetRecord, fileRecord, attributeTypeUuid) {
  const targetAttributes = targetRecord?.patient?.person?.attributes;
  if (!attributeTypeUuid || !Array.isArray(targetAttributes)) {
    return targetRecord;
  }
  if (hasHealthCenter(fileRecord?.patient?.person?.attributes, attributeTypeUuid)) {
    return targetRecord;
  }
  targetRecord.patient.person.attributes = targetAttributes.filter(
    (attr) => attr?.attributeType?.uuid !== attributeTypeUuid
  );
  return targetRecord;
}
