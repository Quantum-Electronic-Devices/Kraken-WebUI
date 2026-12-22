/** Search helpers shared by the search fields. */

/** The shortest part of a UUID that is searched for. Shorter texts, e.g. a "42", are part of many random UUIDs. */
const MIN_UUID_PART = 4;

/** Whether one of the UUIDs contains `needle` (lower case), a part of a UUID of at least MIN_UUID_PART characters. */
export function matchesUuid(uuids, needle) {
  return (
    needle.length >= MIN_UUID_PART &&
    uuids.some((uuid) => typeof uuid === "string" && uuid.toLowerCase().includes(needle))
  );
}
