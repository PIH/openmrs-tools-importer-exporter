
/**
 * Generates a random, strong password (courtesy of AI)
 * @param {number} length - Length of the password to generate. Default is 16.
 * @returns {string} - A randomly generated strong password.
 */
export function generateStrongPassword(length = 16) {
  const upperCaseLetters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  const lowerCaseLetters = 'abcdefghijklmnopqrstuvwxyz';
  const numbers = '0123456789';
  const specialCharacters = '!@#$%^&*()_+[]{}|;:,.<>?';

  // Combine all character pools
  const allCharacters = upperCaseLetters + lowerCaseLetters + numbers + specialCharacters;

  // Ensure password contains at least one character from each pool
  const getRandomChar = (chars) => chars[Math.floor(Math.random() * chars.length)];
  const passwordArray = [
    getRandomChar(upperCaseLetters),
    getRandomChar(lowerCaseLetters),
    getRandomChar(numbers),
    getRandomChar(specialCharacters),
  ];

  // Fill the rest of the password length with random characters from all pools
  for (let i = passwordArray.length; i < length; i++) {
    passwordArray.push(getRandomChar(allCharacters));
  }

  // Shuffle the password to randomize character positions
  return passwordArray.sort(() => Math.random() - 0.5).join('');
}

const UUID_PATTERN = /[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/g;
const UUID_KEY = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const preparedMappings = new WeakMap();

// Splits a mappings object into UUID keys (looked up in one pass) and any other keys (e.g. role names),
// once per mappings object
function prepareMappings(mappings) {
  let prepared = preparedMappings.get(mappings);
  if (!prepared) {
    const uuidMap = new Map();
    const otherEntries = [];
    for (const [key, value] of Object.entries(mappings ?? {})) {
      if (UUID_KEY.test(key)) {
        uuidMap.set(key, value);
      } else {
        otherEntries.push([new RegExp(key, "g"), value]);
      }
    }
    prepared = { uuidMap, otherEntries };
    preparedMappings.set(mappings, prepared);
  }
  return prepared;
}

// Replaces every mapped value in str. UUID keys are replaced in a single pass (find each UUID, look it
// up), so the cost doesn't grow with the number of mappings; other keys keep the old regex replacement.
export function replaceMappings(str, mappings) {
  const { uuidMap, otherEntries } = prepareMappings(mappings);
  let updatedStr = uuidMap.size > 0
    ? str.replace(UUID_PATTERN, uuid => uuidMap.get(uuid) ?? uuid)
    : str;
  for (const [pattern, newValue] of otherEntries) {
    updatedStr = updatedStr.replace(pattern, newValue);
  }
  return updatedStr;
}

export function trimNonAlphanumeric(str) {
    if ( str ) {
        return str.replace(/(^[^a-zA-Z0-9]*)|([^a-zA-Z0-9]*$)/g, '');
    }
    return str;
}

// Recursively decodes HTML entities in all string values of an object.
// &amp; must be decoded first to handle any double-encoded values like &amp;gt; → &gt; → >
export function decodeHtmlEntitiesInObject(obj) {
  if (Array.isArray(obj)) {
    return obj.map(decodeHtmlEntitiesInObject);
  } else if (typeof obj === "object" && obj !== null) {
    return Object.fromEntries(
      Object.entries(obj).map(([key, value]) => [key, decodeHtmlEntitiesInObject(value)])
    );
  } else if (typeof obj === "string") {
    if (!obj.includes("&")) {
      return obj;  // nothing to decode (most strings)
    }
    return obj
      .replace(/&amp;/g, "&")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&apos;/g, "'");
  }
  return obj;
}

// Utility to recursively sanitize JSON objects
// - Removes unnecessary whitespace from strings
// - Provides consistent structure for comparison purposes
export function sanitizeObject(obj)  {
  if (Array.isArray(obj)) {
    return obj
      .sort((a, b) => {
        if (a.uuid && b.uuid) {
          return a.uuid.localeCompare(b.uuid); // Sort by "uuid" if both objects have it
        }
        if (a.encounterRole && b.encounterRole) {
          return a.encounterRole.uuid.localeCompare(b.encounterRole.uuid)  // sort encounter providers by encounter role
        }
        return 0; // No sorting if "uuid" property is missing
      })
      .map(sanitizeObject); // Recursively sanitize elements in arrays
  } else if (typeof obj === "object" && obj !== null) {
    return Object.entries(obj).reduce((acc, [key, value]) => {
      if (value !== undefined) { // drop any undefined properties

        // Recursively sanitize each field in the object, dropping null (and so blank) values: the target leaves
        // null properties out of its REST responses, so null, blank and missing all mean the same thing
        const sanitized = sanitizeObject(value);
        if (sanitized !== null) {
          acc[key] = sanitized;
        }
      }
      return acc;
    }, {});
  } else if (typeof obj === "string") {
    // Treat blank strings as null: OpenMRS stores some empty strings from the source (e.g. a test order's
    // accessionNumber of '') as null on the target, which isn't a real difference (see HAI-1284)
    if (obj.trim() === "") {
      return null;
    }
    // Trim strings, collapse whitespace, and standardize greater than and less than
    return obj.trim()
      .replace(/\s+/g, " ")
      .replace(/&(?!amp;|lt;|gt;)/g, "&amp;")
      .replace(/</g,"&lt;")
      .replace(/>/g,"&gt;");
  }
  return obj; // Return non-object, non-string values as-is
}

// Audit dates (dateCreated, dateChanged) the target can store a second off from the source: the patient's dates
// come back one second earlier or later (HAI-1312). This replaces an earlier workaround that dropped the seconds of
// every dateCreated, which ignored up to 59 seconds and still failed when the second crossed a minute.
const AUDIT_DATE_FIELDS = new Set(['dateCreated', 'dateChanged']);
export const AUDIT_DATE_TOLERANCE_MS = 1000;
let auditDatesWithinTolerance = 0;

/** How many audit dates normalizeAuditDatesForVerification has treated as equal so far. */
export function auditDatesWithinToleranceCount() {
  return auditDatesWithinTolerance;
}

/**
 * Call on the target record and the file contents before verification compares them. Where a dateCreated or
 * dateChanged (at the same place in both records) differs from the file's by at most a second, the file's value is
 * put on the target record.
 */
export function normalizeAuditDatesForVerification(targetRecord, fileRecord) {
  // Keyed by path, with array elements identified by their uuid (or position), so a patient and its person (which
  // share a uuid) are told apart
  const collect = (obj, path, out) => {
    if (Array.isArray(obj)) {
      obj.forEach((item, i) => collect(item, `${path}[${item?.uuid ?? i}]`, out));
    } else if (obj && typeof obj === 'object') {
      for (const [key, value] of Object.entries(obj)) {
        if (AUDIT_DATE_FIELDS.has(key) && typeof value === 'string') {
          out.set(`${path}/${key}`, { obj, key });
        } else if (value && typeof value === 'object') {
          collect(value, `${path}/${key}`, out);
        }
      }
    }
  };
  const fileDates = new Map();
  const targetDates = new Map();
  collect(fileRecord, '', fileDates);
  collect(targetRecord, '', targetDates);
  for (const [id, target] of targetDates) {
    const file = fileDates.get(id);
    const t = Date.parse(target.obj[target.key]);
    const f = file && Date.parse(file.obj[file.key]);
    if (file && target.obj[target.key] !== file.obj[file.key] && !Number.isNaN(t) && !Number.isNaN(f)
      && Math.abs(t - f) <= AUDIT_DATE_TOLERANCE_MS) {
      target.obj[target.key] = file.obj[file.key];
      auditDatesWithinTolerance++;
    }
  }
}

/**
 * This method recursively processes all datetime fields in the object and for dates at midnight and
 * for dates at a second before midnight it strips the timezone component
 *
 * This is to handle cases when we are migration data between two servers with different time zones; the assumption
 * we are making is that if the event happened exactly at midnight or exactly the second before minute, this is
 * not a "real-time" entry but a retrospective entry we want to record as happening at "midnight" or a "second
 * before midnight" (ie at the end of the day) regardless of time zone
 *
 * @param obj
 * @returns {Object}
 */
const isoRegexMidnight = /^(\d{4}-\d{2}-\d{2}T00:00:00)(\.\d+)?(Z|[+-]\d{2}(:)?\d{2})?$/;
const isoRegexSecondBeforeMidnight = /^(\d{4}-\d{2}-\d{2}T23:59:59)(\.\d+)?(Z|[+-]\d{2}(:)?\d{2})?$/;
const stripTime = (isoString) => {
  const midnightMatch = isoRegexMidnight.exec(isoString);
  if (midnightMatch) {
    return midnightMatch[1]; // YYYY-MM-DDTHH:MM:SS
  }
  const secondBeforeMidnightMatch = isoRegexSecondBeforeMidnight.exec(isoString);
  if (secondBeforeMidnightMatch) {
    return secondBeforeMidnightMatch[1]; // YYYY-MM-DDTHH:MM:SS
  }
  return isoString;
}
export function stripTimeComponentFromDatesAtMidnightAndSecondBeforeMidnight(obj) {
  return processISODates(obj, stripTime);
}

export function convertHaiti2016TimesToDaylightSavings(obj) {

  // Define the DST start and end times for New York in 2016
  const dstStart = new Date("2016-03-13T02:00:00-05:00"); // Eastern Standard Time (UTC-5:00)
  const dstEnd = new Date("2016-11-06T02:00:00-04:00");   // Eastern Daylight Time (UTC-4:00)

  const convertTime = (isoString) => {
    // Parse the input date
    const inputDate = new Date(isoString);
    // Check if the input date is during DST 2106 (between dstStart and dstEnd)
    if (inputDate >= dstStart && inputDate < dstEnd) {
      // If within DST, convert the date to UTC-4:00
      const offsetDate = new Date(inputDate.getTime() - (4 * 60 * 60 * 1000)); // Subtract 4 hours to convert to UTC-4
      // Return the result as an ISO string with the UTC timezone suffix
      return offsetDate.toISOString().replace("Z", "-0400");
    }
    // If not during DST, return the original date
    return isoString;
  }
  return processISODates(obj, convertTime);
}

/**
 * Recursively processes all properties of a JavaScript object that are ISO date strings.
 *
 * @param {object} obj - The object to check.
 * @param {function} processDateFunction - Function to process date strings (e.g., convert or transform them).
 * @param {string} path - Used internally for tracking nested keys (provide "" when calling the function).
 */
function processISODates(obj, processDateFunction, path = "") {
  const isoDateRegex = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}(:)?\d{2})$/;

  // Base case: If it's not an object or array, stop processing.
  if (obj === null || typeof obj !== "object") {
    return;
  }

  // Iterate through the keys of the object.
  for (let key in obj) {
    const value = obj[key];
    const currentPath = path ? `${path}.${key}` : key;

    // If the value is a string and matches ISO date format, process it.
    if (typeof value === "string" && isoDateRegex.test(value)) {
      obj[key] = processDateFunction(value, currentPath);
    }

    // If the value is an object or array, process recursively.
    else if (typeof value === "object") {
      obj[key] = processISODates(value, processDateFunction, currentPath);
    }
  }
  return obj;
}

/**
 * Given a list of elements with a uuid, sorts them by uuid
 * Used to enforce a consistent ordering to allow easier verification of data pre-and-post migration
 *
 * @param results
 * @returns {*}
 */
export function sortByUuid(results) {
  return results.sort((a, b) => a.uuid.localeCompare(b.uuid));
}