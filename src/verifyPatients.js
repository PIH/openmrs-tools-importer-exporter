import path from "path";
import fs from "fs/promises"; // Use the promise-based fs API
import {loadMappingFile, loadPatientUuidsFromDir} from "./services/fileService.js";
import { exportPatient } from "./services/exporterService.js";
import logger from './utils/logger.js';
import config from './utils/config.js';
import _ from "lodash"; // Import Lodash for deep object comparison
import { diffString } from "json-diff";
import {replaceMappings,sanitizeObject,convertHaiti2016TimesToDaylightSavings,normalizeAuditDatesForVerification,auditDatesWithinToleranceCount} from "./utils/utils.js";
import {getGlobalProperty, setGlobalProperty} from "./services/openmrsService.js";
import Constants from "./utils/constants.js";
import * as voidedDispenseOrders from "./services/voidedDispenseOrders.js";
import * as sourceDataFixes from "./services/sourceDataFixes.js";
import * as visitsBeforeBirthdate from "./services/visitsBeforeBirthdate.js";
import { removeImportAddedHealthCenter } from "./services/healthCenterAttribute.js";
import * as visitsClosedOnTarget from "./services/visitsClosedOnTarget.js";
import * as coreSaveDefaults from "./services/coreSaveDefaults.js";
import { recordFailure } from "./services/verifyFailures.js";

const USER_MAPPINGS_FILE_PATH = config.EXPORT_USER_MAPPINGS_FILE ? path.join(config.EXPORT_USER_MAPPINGS_FILE) : undefined;
const userMappings = USER_MAPPINGS_FILE_PATH ? loadMappingFile(USER_MAPPINGS_FILE_PATH) : [];

const PATIENT_IDENTIFIERS_MAPPINGS_FILE_PATH = config.EXPORT_PATIENT_IDENTIFIERS_MAPPINGS_FILE ? path.join(config.EXPORT_PATIENT_IDENTIFIERS_MAPPINGS_FILE) : undefined;
const patientIdentifiersMappings = PATIENT_IDENTIFIERS_MAPPINGS_FILE_PATH ? loadMappingFile(PATIENT_IDENTIFIERS_MAPPINGS_FILE_PATH) : [];

const PROVIDER_MAPPINGS_FILE_PATH = config.EXPORT_PROVIDER_MAPPINGS_FILE ? path.join(config.EXPORT_PROVIDER_MAPPINGS_FILE) : undefined;
const providerMappings = PROVIDER_MAPPINGS_FILE_PATH ? loadMappingFile(PROVIDER_MAPPINGS_FILE_PATH) : [];

const CONCEPT_NAME_MAPPINGS_FILE_PATH = config.EXPORT_CONCEPT_NAME_MAPPINGS_FILE ? path.join(config.EXPORT_CONCEPT_NAME_MAPPINGS_FILE) : undefined;
const conceptNameMappings = CONCEPT_NAME_MAPPINGS_FILE_PATH ? loadMappingFile(CONCEPT_NAME_MAPPINGS_FILE_PATH) : [];

const WORKFLOW_STATE_MAPPINGS_FILE_PATH = config.EXPORT_PROGRAM_WORKFLOW_STATE_MAPPINGS_FILE ? path.join(config.EXPORT_PROGRAM_WORKFLOW_STATE_MAPPINGS_FILE) : undefined;
const workflowStateMappings = WORKFLOW_STATE_MAPPINGS_FILE_PATH ? loadMappingFile(WORKFLOW_STATE_MAPPINGS_FILE_PATH) : [];

// Define a batch size
const BATCH_SIZE = 20;

// Directories
const SUCCESS_DIR = path.join(config.TARGET_DIR, 'successful');
const VERIFIED_DIR = path.join(config.TARGET_DIR, 'verified');
const FAILED_VERIFICATION_DIR = path.join(config.TARGET_DIR, 'failed_verification');

// Ensure directories exist
async function ensureDirectories() {
  try {
    await fs.mkdir(VERIFIED_DIR, { recursive: true });
    await fs.mkdir(FAILED_VERIFICATION_DIR, { recursive: true });
  } catch (error) {
    logger.error('Failed to create necessary directories:', error);
  }
}

// Load UUIDs from the "successful" directory
const uuids = loadPatientUuidsFromDir(SUCCESS_DIR);

async function verifyPatients() {

  try {
    // set the max results to very high results so we don't have to fetch in batches
    await setGlobalProperty(Constants.GP_MAX_RESULTS_ABSOLUTE, "99999", 'TARGET');
    const globalPropertyAbsolute = await getGlobalProperty(Constants.GP_MAX_RESULTS_ABSOLUTE, 'TARGET');
    if (globalPropertyAbsolute.value !== "99999") {
      throw new Error();
    }
    await setGlobalProperty(Constants.GP_MAX_RESULTS_DEFAULT, "99999", 'TARGET');
    const globalPropertyDefault = await getGlobalProperty(Constants.GP_MAX_RESULTS_DEFAULT, 'TARGET');
    if (globalPropertyDefault.value !== "99999") {
      throw new Error();
    }
  }
  catch (err) {
    throw new Error('Failed to set global properties for max results: ' + err.message);
  }

  try {
    await ensureDirectories(); // Ensure the output directories exist

    // Function to process a single batch of UUIDs
    const processBatch = async (batch) => {
      const verifyPromises = batch.map(async (uuid) => {
        try {
          // Fetch remote patient record
          const patientRecord = await exportPatient(uuid, 'TARGET');

          // Compare with file contents
          const patientFilePath = path.join(SUCCESS_DIR, `${uuid}_patient.json`);
          const fileExists = await fs
            .access(patientFilePath)
            .then(() => true)
            .catch(() => false);

          if (!fileExists) {
            logger.error(`❌ File ${patientFilePath} not found for UUID ${uuid}`);
            return;
          }

          const fileContents = await fs.readFile(patientFilePath, 'utf-8');
          const allMappings = Object.assign({}, providerMappings, userMappings, patientIdentifiersMappings, workflowStateMappings, conceptNameMappings);
          let parsedFileContents = JSON.parse(replaceMappings(fileContents, allMappings));

          // The importer adds a Health Center attribute only when the export file has none: ignore it only then.
          // An attribute that was already in the export file is compared like any other.
          removeImportAddedHealthCenter(patientRecord, parsedFileContents, config.OPENMRS_HEALTH_CENTER_ATTRIBUTE_UUID);

          // confirm Haiti time zone times from 2016 to Eastern
          if (config.CONVERT_HAITI_2016_DATES_DURING_VERIFICATION) {
             parsedFileContents  = convertHaiti2016TimesToDaylightSavings(parsedFileContents);
          }

          // TEMPORARY (HAI-1305)
          voidedDispenseOrders.normalizeForVerification(patientRecord);
          voidedDispenseOrders.normalizeForVerification(parsedFileContents);

          // TEMPORARY (HAI-1306)
          sourceDataFixes.normalizeForVerification(patientRecord, parsedFileContents);
          sourceDataFixes.normalizeEncodedTextForVerification(patientRecord, parsedFileContents, uuid);   // UHM-9691
          visitsBeforeBirthdate.normalizeForVerification(patientRecord, parsedFileContents);   // TEMPORARY (HAI-1311)

          // Visits open in the export that the target's stale-visit task closed after the import (as the daemon user)
          visitsClosedOnTarget.normalizeForVerification(patientRecord, parsedFileContents);

          // Values the target fills in on save that the export doesn't have: a preferred address, the obs location,
          // the person's dateCreated on a patient dated before its person
          coreSaveDefaults.normalizePatientDateCreatedForVerification(patientRecord, parsedFileContents);
          coreSaveDefaults.normalizePreferredAddressForVerification(patientRecord, parsedFileContents);
          coreSaveDefaults.normalizeObsLocationForVerification(patientRecord, parsedFileContents);

          // The order of an encounter's providers, and of a patient's visits, isn't meaningful and REST doesn't return
          // them in a fixed order (a visit closed on the target can move)
          sortEncounterProviders(patientRecord);
          sortEncounterProviders(parsedFileContents);
          visitsClosedOnTarget.sortVisits(patientRecord);
          visitsClosedOnTarget.sortVisits(parsedFileContents);

          // Audit dates the target stores a second off (see utils.js); after sorting, so providers line up
          normalizeAuditDatesForVerification(patientRecord, parsedFileContents);

          // Sanitize both objects (remove whitespace and normalize structure)
          const sanitizedPatientRecord = sanitizeObject(patientRecord);
          const sanitizedFileContents = sanitizeObject(parsedFileContents);

          // Compare the sanitized objects using Lodash isEqual
          if (_.isEqual(sanitizedPatientRecord, sanitizedFileContents)) {
            // Files match; move to verified
            const targetPath = path.join(VERIFIED_DIR, `${uuid}_patient.json`);
            await fs.rename(patientFilePath, targetPath);
            logger.info(`✅ Patient ${uuid} verified successfully.`);
          } else {
            // Files differ; log differences and move to failed_verification
            const targetPath = path.join(FAILED_VERIFICATION_DIR, `${uuid}_patient.json`);
            await fs.rename(patientFilePath, targetPath);

            // The differing fields (names only, no values) in LOG_HOME/verify-failures.csv
            await recordFailure(uuid, sanitizedFileContents, sanitizedPatientRecord)
              .catch((err) => logger.warn(`Could not add patient ${uuid} to verify-failures.csv: ${err.message}`));

            // Log the differences in sanitized objects
            const differences = diffString(sanitizedFileContents, sanitizedPatientRecord);
            logger.warn(
              `⚠️  Verification failed for patient ${uuid}. Differences:\n${differences}`
            );
          }
        } catch (error) {
          logger.error(`❌ Failed to verify or process patient ${uuid}:`, error);
        }
      });

      // Wait for all promises in the batch to complete
      await Promise.all(verifyPromises);
    };

    // Process UUIDs in batches
    for (let i = 0; i < uuids.length; i += BATCH_SIZE) {
      const batch = uuids.slice(i, i + BATCH_SIZE);
      logger.info(`🚀 Starting batch ${Math.floor(i / BATCH_SIZE) + 1}...`);
      await processBatch(batch); // Process the current batch and wait for completion
    }

    // All batches completed
    logger.info('🎉 All patients processed for verification.');
    logger.info(`Patients imported with visits before their birthdate, audit fields of the patient not compared (HAI-1311): ${visitsBeforeBirthdate.normalizedCount()}`);
    logger.info(`dateCreated/dateChanged within a second of the source, treated as equal: ${auditDatesWithinToleranceCount()}`);
    logger.info(`Visits open in the export and closed on the target by the daemon user (its stale-visit task), treated as equal: ${visitsClosedOnTarget.normalizedCount()}`);
    logger.info(`Patients dated before their person whose target dateCreated is the person's, treated as equal: ${coreSaveDefaults.patientDateCreatedCount()}`);
    logger.info(`Patients with no preferred address in the export whose address core made preferred, treated as equal: ${coreSaveDefaults.preferredAddressCount()}`);
    logger.info(`Obs with no location in the export given the encounter's location by core, treated as equal: ${coreSaveDefaults.obsLocationCount()}`);
    logger.info(`Obs text with one level of HTML encoding removed on the target, treated as equal (UHM-9691): ${sourceDataFixes.encodedTextNormalizedCount()}`);
  } catch (error) {
    // Catch unexpected errors
    logger.error('⚠️ Unexpected error occurred while verifying patients:', error);
  }

  try {
    await setGlobalProperty(Constants.GP_MAX_RESULTS_ABSOLUTE, Constants.MAX_RESULTS_ABSOLUTE, 'TARGET');
    const globalPropertyAbsolute = await getGlobalProperty(Constants.GP_MAX_RESULTS_ABSOLUTE, 'TARGET');
    if (globalPropertyAbsolute.value !== Constants.MAX_RESULTS_ABSOLUTE) {
      throw new Error();
    }
    await setGlobalProperty(Constants.GP_MAX_RESULTS_DEFAULT, Constants.MAX_RESULTS_DEFAULT, 'TARGET');
    const globalPropertyDefault = await getGlobalProperty(Constants.GP_MAX_RESULTS_DEFAULT, 'TARGET');
    if (globalPropertyDefault.value !== Constants.MAX_RESULTS_DEFAULT) {
      throw new Error();
    }
  }
  catch (err) {
    throw new Error('Failed to re-set global properties for max results: ' + err.message);
  }
}

/**
 * Sorts each encounter's providers (by provider and role, then date created), in place, so their order isn't compared.
 * Runs before the audit dates are compared, so a date created a second off doesn't change the order.
 */
function sortEncounterProviders(record) {
  const key = ep => [ep.provider?.uuid, ep.encounterRole?.uuid, ep.dateCreated].join('|');
  const encounters = [...(record?.encounters ?? []), ...(record?.[voidedDispenseOrders.VOIDED_RECORDS_KEY]?.encounters ?? [])];
  for (const encounter of encounters) {
    if (Array.isArray(encounter.encounterProviders)) {
      encounter.encounterProviders.sort((a, b) => key(a).localeCompare(key(b)));
    }
  }
}

// Start the verification process
verifyPatients();